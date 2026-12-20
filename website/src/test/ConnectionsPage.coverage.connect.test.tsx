// Render-level coverage of the Connections page's connect flow: installing a
// provider, the mint and its approval link, waiting for approval, relaying the
// loopback return address, the authorization status feed and the approval tab.
// ConnectionsPage.coverage.test.tsx covers the rest of the page, and its header
// explains the seams. The api mock, the OAuthAppPanel stub and the beforeEach below are
// copied from it word for word; the shared fixtures are in
// ConnectionsPage.coverageTestUtils.tsx.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { screen, fireEvent, waitFor, within, act } from '@testing-library/react'
import { replaceMessages } from '../store/chatSlice'

const mcpServers = vi.fn()
const mcpProbe = vi.fn()
const mcpApply = vi.fn()
const mcpCustomAdd = vi.fn()
const mcpCustomGet = vi.fn()
const mcpCustomUpdate = vi.fn()
const mcpOAuthRelay = vi.fn()
const connectionsMint = vi.fn()
const connectionsMintState = vi.fn()
const connectionsPremint = vi.fn()
const connectionsStatus = vi.fn()
const connectionsCancel = vi.fn()
const connectionsDisconnect = vi.fn()
const connectionsTest = vi.fn()

vi.mock('../api/client', () => ({
  // A real-shaped class, not a stub: `testConnection`'s 409 handling narrows
  // with `e instanceof ApiError` before it may read `.status`/`.body`, so a
  // bare object would make every rejection fall through to the generic
  // action_failed message and the single-flight branch would never run.
  ApiError: class ApiError extends Error {
    status: number
    body: string
    constructor(status: number, message: string, body = '') {
      super(message)
      this.name = 'ApiError'
      this.status = status
      this.body = body
    }
  },
  api: {
    mcpServers: (...a: unknown[]) => mcpServers(...a),
    mcpProbe: (...a: unknown[]) => mcpProbe(...a),
    mcpApply: (...a: unknown[]) => mcpApply(...a),
    mcpCustomAdd: (...a: unknown[]) => mcpCustomAdd(...a),
    mcpCustomGet: (...a: unknown[]) => mcpCustomGet(...a),
    mcpCustomUpdate: (...a: unknown[]) => mcpCustomUpdate(...a),
    mcpOAuthRelay: (...a: unknown[]) => mcpOAuthRelay(...a),
    connectionsMint: (...a: unknown[]) => connectionsMint(...a),
    connectionsMintState: (...a: unknown[]) => connectionsMintState(...a),
    connectionsPremint: (...a: unknown[]) => connectionsPremint(...a),
    connectionsStatus: (...a: unknown[]) => connectionsStatus(...a),
    connectionsCancel: (...a: unknown[]) => connectionsCancel(...a),
    connectionsDisconnect: (...a: unknown[]) => connectionsDisconnect(...a),
    connectionsTest: (...a: unknown[]) => connectionsTest(...a),
    connectionsAppManifests: () => Promise.resolve({ schema_version: 1, apps: {} }),
  },
}))

// The OAuth app part a card opens is its own unit (OAuthAppPanel.test.tsx).
vi.mock('../pages/connections/OAuthAppPanel', async () => ({
  OAuthDraftsContext: (await vi.importActual<typeof import('react')>('react')).createContext<(slug: string, dirty: boolean) => void>(() => {}),
  OAuthClientWrittenContext: (await vi.importActual<typeof import('react')>('react')).createContext<(slugs: string[]) => void>(() => {}),
  OAuthDraftValuesContext: (await vi.importActual<typeof import('react')>('react')).createContext({ get: () => undefined, set: () => {} }),
  OAuthAppPanel: ({ settingSlug }: { settingSlug: string }) => <div data-testid={`oauth-app-${settingSlug}`} />,
}))

import {
  NOTION_URL,
  server,
  banner,
  mount,
  card,
  deferred,
} from './ConnectionsPage.coverageTestUtils'
import ConnectionsPage from '../pages/connections/ConnectionsPage'
import { ApiError } from '../api/client'
import { renderWithProviders } from './helpers'
// At module scope: the first load of every catalog takes seconds, and more under
// host load, which is too long to spend inside one test's timeout.
import { i18next } from '../i18n/all'

beforeEach(() => {
  mcpServers.mockReset().mockResolvedValue([])
  mcpProbe.mockReset().mockResolvedValue([])
  mcpApply.mockReset().mockResolvedValue({ ok: true })
  mcpCustomAdd.mockReset().mockResolvedValue({ ok: true, added: [], enabled: true })
  // Stored spec deliberately carries OAuth hints, so the reconnect assertions
  // pin that a url rewrite round-trips them instead of clearing them.
  mcpCustomGet.mockReset().mockResolvedValue({
    name: 'notion',
    spec: { url: 'https://old.example/mcp', scopes: ['read'], clientId: 'client-1' },
    enabled: true,
  })
  mcpCustomUpdate.mockReset().mockResolvedValue({ ok: true, name: 'notion' })
  mcpOAuthRelay.mockReset().mockResolvedValue({ ok: true })
  connectionsMint.mockReset().mockResolvedValue({
    ok: true, slug: 'notion', state: 'minting', token: 'tok1',
  })
  connectionsMintState.mockReset().mockResolvedValue({
    slug: 'notion', state: 'minting', token: 'tok1',
  })
  connectionsPremint.mockReset().mockResolvedValue({ ok: true, preminting: ['notion'] })
  // Authorization axis: empty by default, so the reachability-derived card states
  // these tests assert on are unchanged by the status feed.
  connectionsStatus.mockReset().mockResolvedValue({ schema_version: 1, connections: [] })
  connectionsCancel.mockReset().mockResolvedValue({ ok: true, slug: 'notion', dropped: true })
  connectionsDisconnect.mockReset().mockResolvedValue({
    ok: true,
    grantRemoved: true,
    grantSurviving: [],
    entryRemoved: true,
    grantSharedWith: [],
  })
  connectionsTest.mockReset().mockResolvedValue({
    schema_version: 1,
    slug: 'notion',
    verdict: 'usable',
    code: 'tools_available',
    toolCount: 2,
  })
})

describe('a row at a variant of the registry URL', () => {
  it.each([
    ['a trailing slash', `${NOTION_URL}/`],
    ['another letter case', NOTION_URL.replace('mcp.notion.com', 'MCP.Notion.com')],
  ])('with %s: Connect writes the registry URL onto the row before it starts the sign-in', async (_case, url) => {
    mcpServers.mockResolvedValue([server({ url, status: 'needs_auth' })])
    mcpCustomGet.mockResolvedValue({ name: 'notion', spec: { url }, enabled: true })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('notion'))
    // The card owns the row, so it never adds a second `notion` entry (the
    // gateway answers that with 409 "name already in use").
    expect(mcpCustomAdd).not.toHaveBeenCalled()
    expect(mcpCustomUpdate).toHaveBeenCalledWith('notion', { url: NOTION_URL })
    // No sign-in starts against the variant URL: the rewrite comes first.
    expect(mcpCustomUpdate.mock.invocationCallOrder[0]).toBeLessThan(connectionsMint.mock.invocationCallOrder[0])
  })
})

describe('a row the gateway marks unconfigured', () => {
  it('still belongs to its card: a held grant shows Connected with Disconnect, not a second Connect', async () => {
    // Slack was connected, then its OAuth Apps record was removed: the grant is
    // still held, and the gateway marks the row `connectionUnconfigured`.
    mcpServers.mockResolvedValue([
      server({ name: 'slack', url: 'https://mcp.slack.com/mcp', status: 'needs_auth', connectionUnconfigured: true }),
    ])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'slack', status: 'connected', grantPresent: true }],
    })
    mount()

    await waitFor(() => expect(card('slack')).toHaveAttribute('data-state', 'connected'))
    expect(within(card('slack')).getByRole('button', { name: /Disconnect/ })).toBeInTheDocument()
    expect(within(card('slack')).queryByRole('button', { name: 'Connect' })).toBeNull()
  })
})

describe('connecting a new provider', () => {
  it('installs the registry endpoint, probes, and moves the card to waiting', async () => {
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    // The new entry requests the registry's scopes, the same list the warm path
    // sends, so the cold mint does not fall back to the provider's default grant.
    await waitFor(() => expect(mcpCustomAdd).toHaveBeenCalledWith({ notion: { url: NOTION_URL, scopes: ['default'] } }, true))
    expect(mcpProbe).toHaveBeenCalled()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    // jsdom grants no window, so `window.open` returns null and this click lands
    // on the refused-tab path -- where the neutral heading is the correct copy,
    // because there is no browser page to finish approving in. Asserted as an
    // absence: the neutral wording shares its text with the state badge, so a
    // positive match cannot tell the two apart. The granted-tab wording is
    // asserted in `the approval tab` below, against a stubbed open.
    expect(screen.queryByText('Finish approving in your browser…')).toBeNull()
  })

  it('asks for the approval URL instead of waiting for one', async () => {
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    // Ordered after the install: the mint activates a spec derived from the entry.
    await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('notion'))
    expect(mcpCustomAdd).toHaveBeenCalled()
  })

  it('renders the minted approval link once the mint is waiting', async () => {
    const minted = 'https://mcp.notion.com/authorize?state=minted'
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: minted })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    const link = await waitFor(() =>
      within(card('notion')).getByRole('link', { name: /Re-open approval/ }),
    )
    expect(link).toHaveAttribute('href', minted)
  })

  it('offers no link while the mint has not produced one', async () => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    expect(within(card('notion')).queryByRole('link', { name: /Re-open approval/ })).toBeNull()
  })

  it('never enters the waiting state when the mint request is rejected', async () => {
    connectionsMint.mockRejectedValue(new Error('mint refused'))
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    // A suppressed rejection left the card spinning on a mint that was never
    // started; the failure has to reach the card's error surface instead.
    await waitFor(() => expect(screen.getByText(/mint refused/)).toBeInTheDocument())
    expect(card('notion')).not.toHaveAttribute('data-state', 'waiting-for-approval')
  })

  it.each(['failed', 'expired'] as const)('stops waiting when the mint reports %s', async state => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    connectionsMintState.mockResolvedValue({ slug: 'notion', state, reason: 'mint_timeouterror' })

    // Terminal means no URL is coming: the spinner must not outlive the mint.
    await waitFor(
      () => expect(card('notion')).not.toHaveAttribute('data-state', 'waiting-for-approval'),
      { timeout: 8000 },
    )
  }, 15000)

  it.each([
    {
      reason: 'mint_timeouterror',
      state: 'failed',
      expected: 'Couldn\'t finish this action. Authorization setup timed out before an approval address was ready. Try connecting again.',
    },
    {
      reason: 'mint_process_gone',
      state: 'expired',
      expected: 'Couldn\'t finish this action. The authorization process stopped before approval finished. Try connecting again.',
    },
    {
      reason: 'mint_server_absent',
      state: 'failed',
      expected: 'Couldn\'t finish this action. The MCP server entry disappeared before authorization could start. Try connecting again.',
    },
    {
      reason: 'mint_kiro_cli_missing',
      state: 'failed',
      expected: 'Couldn\'t finish this action. Kiro Crew cannot sign in to Notion on this machine yet.',
    },
    {
      reason: 'mint_saved_sign_in_off',
      state: 'failed',
      expected: 'Couldn\'t finish this action. Turn on Remember MCP sign-ins across sessions in Settings, then press Connect again.',
    },
    {
      reason: 'mint_saved_sign_in_off_local',
      state: 'failed',
      expected: 'Couldn\'t finish this action. Set agent.kas_persist_mcp_sign_in to true in config.local.json, then press Connect again.',
    },
    {
      reason: 'mint_kiro_cli_signed_out',
      state: 'failed',
      expected: 'Couldn\'t finish this action. Connect needs kiro-cli installed and signed in on this machine. Install kiro-cli, run kiro-cli login, then try connecting again.',
    },
    {
      reason: 'mint_url_rejected',
      state: 'failed',
      expected: "Couldn't finish this action. The provider's approval address held credential-like data and was not shown.",
    },
    {
      reason: 'mint_future_reason',
      state: 'failed',
      expected: 'Couldn\'t finish this action. Authorization setup failed before an approval address was ready. Try connecting again.',
    },
  ])('explains $state mint reason $reason', async ({ reason, state, expected }) => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state, reason, token: 'tok1' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(expected)
    })
  })

  it('names the Kiro Crew sign-in switch, never kiro-cli, when a Connect it would serve finds no kiro-cli', async () => {
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false, crewSignInOffered: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_kiro_cli_missing', token: 'tok1',
    })
    mount()
    await waitFor(() => expect(connectionsStatus).toHaveBeenCalled())

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        'Couldn\'t finish this action. Turn on MCP sign-in by Kiro Crew, then press Connect again.',
      )
    })
    expect(card('notion')).not.toHaveTextContent('kiro-cli')
    const link = within(card('notion')).getByRole('link', { name: 'Open Kiro Crew sign-in setting' })
    expect(link.getAttribute('href')).toContain('feature-previews')
  })

  it('names the Kiro Crew sign-in switch when turning it on would serve a card whose server asked no sign-in', async () => {
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false, backendLacksOauth: true, crewSignInOffered: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_no_sign_in_request', token: 'tok1',
    })
    mount()
    await waitFor(() => expect(connectionsStatus).toHaveBeenCalled())

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. Turn on MCP sign-in by Kiro Crew, then connect Notion again.",
      )
    })
    const link = within(card('notion')).getByRole('link', { name: 'Open Kiro Crew sign-in setting' })
    expect(link.getAttribute('href')).toContain('feature-previews')
  })

  it.each([
    { label: 'on a backend that keeps the OAuth client', row: undefined },
    {
      label: 'where the switch cannot serve this card (locked, or a backend the bridge never reaches)',
      row: { slug: 'notion', status: 'not_connected', grantPresent: false, backendLacksOauth: true },
    },
  ])('says a retry will not help for a server that asked no sign-in $label', async ({ row }) => {
    if (row) connectionsStatus.mockResolvedValue({ schema_version: 1, connections: [row] })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_no_sign_in_request', token: 'tok1',
    })
    mount()
    if (row) await waitFor(() => expect(connectionsStatus).toHaveBeenCalled())

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. Notion did not ask for a sign-in. Connecting again here ends the same way.",
      )
    })
    expect(within(card('notion')).queryByRole('link', { name: 'Open Kiro Crew sign-in setting' })).toBeNull()
  })

  it.each([
    { state: 'expired', reason: undefined },
    { state: 'expired', reason: 'crew_oauth_consent_expired' },
  ] as const)('says the sign-in timed out on $state with reason $reason', async ({ state, reason }) => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state, reason, token: 'tok1' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert'))
        .toHaveTextContent('Couldn\'t finish this action. Sign-in timed out. Connect again.')
    })
  })

  it('keeps a stored grant its Connect could not prove off the Connected badge', async () => {
    // The grant files are on disk (grantPresent) and the tokenless probe answers
    // needs_auth -- the pair that otherwise folds to Connected.
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_grant_unproven', token: 'tok1',
    })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        'Couldn\'t finish this action. The saved sign-in could not be confirmed. Try connecting again.',
      )
      expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    })
    // The card states the known failure instead of the indeterminate hedge.
    expect(card('notion')).toHaveTextContent('The saved sign-in for Notion no longer works. Connect to sign in again.')
    expect(card('notion')).not.toHaveTextContent('cannot see the authorization')

    // A later mint that proves the grant gives the badge back.
    // The first attempt's mint row leaves the cache on a 0 ms gc timer. A person
    // never clicks again inside that tick; this test would, and then reads the
    // old row as the new attempt's, so let the timer run first.
    await act(() => new Promise(resolve => setTimeout(resolve, 0)))
    // Each attempt gets its own row token, as the gateway issues one per POST.
    connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 'tok2' })
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'granted', token: 'tok2' })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Connect' }))
    // The second attempt's verdict arrives on the next 2 s mint poll, past
    // waitFor's 1 s default; the other mint-poll waits here allow 8 s too.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'), { timeout: 8000 })
  })

  it('keeps a stored grant off the Connected badge when its reconnect sign-in is refused', async () => {
    // A reconnect whose check disproved the stored grant mints a URL; the provider
    // then refuses the code. The grant files stay on disk (grantPresent) and the
    // probe answers needs_auth, the pair that otherwise folds to Connected.
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_sign_in_rejected', token: 'tok1',
    })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert'))
        .toHaveTextContent('Couldn\'t finish this action. The provider did not accept the sign-in. Connect again.')
      expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    })
  })

  it('keeps a chat completion from before a failed check off the Connected badge', async () => {
    // An older chat banner says the grant completed; the Connect that follows
    // fails its check, so that banner must not bring Connected back.
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_grant_unproven', token: 'tok1',
    })
    mount({ chat: { messages: [banner('notion', { completed: true })] } })

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent('The saved sign-in could not be confirmed.')
      expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    })
  })

  it('re-reads the status feed when the page mounts again', async () => {
    // The app's client never marks a query stale, so without an explicit
    // refetch a remount would show the verdict cached before a Connect.
    const page = <ConnectionsPage servicesEnabled />
    const { rerender } = renderWithProviders(page, { queryDefaults: { staleTime: Infinity } })
    await waitFor(() => expect(connectionsStatus).toHaveBeenCalledTimes(1))

    rerender(<div />)
    rerender(page)

    await waitFor(() => expect(connectionsStatus).toHaveBeenCalledTimes(2))
  })

  it('says the cards may be stale when the status feed fails', async () => {
    connectionsStatus.mockRejectedValue(new Error('gateway down'))
    mount()

    expect(await screen.findByText('Connection status could not be loaded. Cards may be out of date.'))
      .toBeInTheDocument()
  })

  it("does not surface another tab's expired mint reason", async () => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting', token: 'tok1' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'expired', reason: 'mint_process_gone', token: 'tok2',
    })

    await waitFor(
      () => expect(card('notion')).not.toHaveAttribute('data-state', 'waiting-for-approval'),
      { timeout: 8000 },
    )
    expect(within(card('notion')).queryByRole('alert')).toBeNull()
  }, 15000)

  it('probes for fresh status when the mint reports granted', async () => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    mcpProbe.mockClear()
    connectionsStatus.mockClear()
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'granted' })

    // The cached status predates consent; without a re-probe the card keeps its
    // pre-consent error after authorization succeeded.
    await waitFor(() => expect(mcpProbe).toHaveBeenCalled(), { timeout: 8000 })
    // Same staleness on the authorization axis: the 30s status poll would
    // otherwise keep serving the pre-consent verdict (grantPresent=false),
    // downgrading the just-connected card for up to a full interval.
    await waitFor(() => expect(connectionsStatus).toHaveBeenCalled(), { timeout: 8000 })
  }, 15000)

  it('clears the wait on an expired mint and keeps the entry', async () => {
    let installed = false
    const installedList = () => (installed ? [server({ status: 'unknown' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsMint.mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 'aaa' })
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting', token: 'aaa' })
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    mcpApply.mockClear()
    const callsAtFlip = connectionsMintState.mock.calls.length
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'expired', token: 'aaa' })

    // Wait for the feed to deliver the expired row. Exactly one delivery is what
    // the effect needs -- and all it will get, since clearing the wait disables
    // the query.
    await waitFor(
      () => expect(connectionsMintState.mock.calls.length).toBeGreaterThan(callsAtFlip),
      { timeout: 8000 },
    )

    // Nothing deletes configuration on a timeout: the entry stays so the user can
    // retry with Connect or remove it with Disconnect.
    expect(connectionsDisconnect).not.toHaveBeenCalled()
    expect(installed).toBe(true)
  }, 15000)

  it('shows the connecting label while the install is in flight', async () => {
    const pending = deferred<{ ok: boolean }>()
    mcpCustomAdd.mockReturnValue(pending.promise)
    mount()

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    expect(await screen.findByRole('button', { name: 'Connecting…' })).toBeDisabled()
    pending.resolve({ ok: true })
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
  })

  it('uninstalls the just-created entry when the wait is cancelled', async () => {
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    // The probe has not surfaced the entry yet, so Cancel falls back to the slug
    // the connect just wrote — and says nothing, because the user asked for this.
    await waitFor(() => expect(mcpApply).toHaveBeenCalledWith([{ name: 'notion', uninstall: true }]))
    // Cancel must never reach the revoking endpoint: the grant is endpoint-keyed,
    // so revoking here could deauthorize a different entry at the same URL.
    expect(connectionsDisconnect).not.toHaveBeenCalled()
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-connected'))
  })

  it('cancelling a reconnect stops waiting without destroying the existing entry', async () => {
    mcpServers.mockResolvedValue([server({ status: 'error', enabled: true })])
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: /Reconnect/ })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
    expect(connectionsDisconnect).not.toHaveBeenCalled()
  })

  it('keeps a pre-registered connect waiting on a healthy server until its mint reports', async () => {
    const gmail = { ...server(), name: 'gmail', url: 'https://gmailmcp.googleapis.com/mcp/v1', status: 'needs_auth' }
    mcpServers.mockResolvedValue([gmail])
    connectionsMint.mockResolvedValue({ ok: true, slug: 'gmail', state: 'minting', token: 'tok1' })
    connectionsMintState.mockResolvedValue({ slug: 'gmail', state: 'minting', token: 'tok1' })
    const { queryClient } = mount()
    const row = () => document.getElementById('connection-gmail') as HTMLElement
    const google = await waitFor(() => {
      const el = document.getElementById('connection-google')
      if (!el) throw new Error('no Google entry')
      return el
    })
    if (!row()) fireEvent.click(within(google).getByRole('button', { name: /Choose Google products/ }))
    fireEvent.click(await waitFor(() => within(row()).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(row()).toHaveAttribute('data-state', 'waiting-for-approval'))

    // Google answers tools/list without credentials, so the probe reads healthy.
    mcpServers.mockResolvedValue([{ ...gmail, status: 'ok' }])
    const reads = mcpServers.mock.calls.length
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })
    await waitFor(() => expect(mcpServers.mock.calls.length).toBeGreaterThan(reads))
    expect(row()).toHaveAttribute('data-state', 'waiting-for-approval')

    connectionsMintState.mockResolvedValue({ slug: 'gmail', state: 'failed', reason: 'mint_no_sign_in_request', token: 'tok1' })
    await waitFor(() => {
      expect(row().textContent).toContain("Couldn't finish this action.")
    }, { timeout: 8000 }).catch(e => {
      throw new Error(`${e}\nROW: ${row().getAttribute('data-state')} ${row().textContent}`)
    })
  }, 15000)

  it.each([
    { label: 'expires', end: { state: 'expired' } },
    { label: 'fails', end: { state: 'failed', reason: 'mint_no_sign_in_request' } },
  ])('never shows a pre-registered connect as connected when its mint $label on a healthy server', async ({ end }) => {
    const gmail = { ...server(), name: 'gmail', url: 'https://gmailmcp.googleapis.com/mcp/v1', status: 'ok' }
    mcpServers.mockResolvedValue([gmail])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'gmail', status: 'not_connected', grantPresent: false }],
    })
    connectionsMint.mockResolvedValue({ ok: true, slug: 'gmail', state: 'minting', token: 'tok1' })
    connectionsMintState.mockResolvedValue({ slug: 'gmail', state: 'minting', token: 'tok1' })
    mount()
    await waitFor(() => expect(connectionsStatus).toHaveBeenCalled())
    const row = () => document.getElementById('connection-gmail') as HTMLElement
    const google = await waitFor(() => {
      const el = document.getElementById('connection-google')
      if (!el) throw new Error('no Google entry')
      return el
    })
    if (!row()) fireEvent.click(within(google).getByRole('button', { name: /Choose Google products/ }))
    fireEvent.click(await waitFor(() => within(row()).getByRole('button', { name: /Connect|Authorize/ })))
    await waitFor(() => expect(row()).toHaveAttribute('data-state', 'waiting-for-approval'))

    connectionsMintState.mockResolvedValue({ slug: 'gmail', token: 'tok1', ...end })
    await waitFor(() => expect(row()).not.toHaveAttribute('data-state', 'waiting-for-approval'), { timeout: 8000 })
    expect(row()).not.toHaveAttribute('data-state', 'connected')
  }, 15000)

  it('clears the local wait once the gateway reports the server healthy', async () => {
    const { queryClient } = mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    // The next status read is what ends the wait — nothing here polls a clock.
    mcpServers.mockResolvedValue([server()])
    await queryClient.invalidateQueries({ queryKey: ['mcp-servers'] })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    expect(within(card('notion')).getByRole('button', { name: /Disconnect/ })).toBeInTheDocument()
  })
})

describe('waiting for approval', () => {
  const waiting = [server({ status: 'unknown' })]

  it('offers the approval link the gateway published', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount({ chat: { messages: [banner('notion', { oauth_url: 'https://notion.example/authorize?x=1' })] } })

    const link = await screen.findByRole('link', { name: /Re-open approval/ })
    expect(link).toHaveAttribute('href', 'https://notion.example/authorize?x=1')
  })

  it('refuses a non-http approval URL and keeps waiting instead of rendering it', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount({ chat: { messages: [banner('notion', { oauth_url: 'javascript:alert(1)' })] } })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    expect(screen.queryByRole('link', { name: /Re-open approval/ })).not.toBeInTheDocument()
    expect(screen.getByText(/Waiting for the approval address/)).toBeInTheDocument()
  })

  it('keeps waiting when the banner carries no address at all', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount({ chat: { slotMessages: { 'slot-1': [banner('notion', {})] } } })

    expect(await screen.findByText(/Waiting for the approval address/)).toBeInTheDocument()
  })

  it('takes the newest banner for a server and ignores older ones', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount({
      chat: {
        slotMessages: {
          'slot-1': [banner('notion', { oauth_url: 'https://old.example/a' }, '2026-03-04T09:00:00.000Z')],
        },
        messages: [banner('notion', { oauth_url: 'https://new.example/b' }, '2026-03-04T11:00:00.000Z')],
      },
    })

    const link = await screen.findByRole('link', { name: /Re-open approval/ })
    expect(link).toHaveAttribute('href', 'https://new.example/b')
  })

  it('ignores banners that name no server', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount({ chat: { messages: [banner('   ', { oauth_url: 'https://nameless.example/a' })] } })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    expect(screen.queryByRole('link', { name: /Re-open approval/ })).not.toBeInTheDocument()
  })

  it('marks the card connected when the banner reports the grant completed', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount({ chat: { messages: [banner('notion', { completed: true })] } })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
  })
})

describe('relaying the loopback return address', () => {
  const waiting = [server({ status: 'unknown' })]

  const relayInput = () => within(card('notion')).getByLabelText('Return address')

  it('rejects an address that is not the loopback callback shape', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: 'https://evil.example/?code=x' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'Paste the full address from your browser. It starts with http://localhost or http://127.0.0.1.',
    )
    expect(relayInput()).toHaveAttribute('aria-invalid', 'true')
    expect(mcpOAuthRelay).not.toHaveBeenCalled()
  })

  it('rejects text that is not a URL at all', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: 'pasted the wrong thing' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))

    expect(await screen.findByRole('alert')).toBeInTheDocument()
    expect(mcpOAuthRelay).not.toHaveBeenCalled()
  })

  it('clears the rejection as soon as the address is edited again', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount()
    const input = await waitFor(relayInput)
    fireEvent.change(input, { target: { value: 'http://localhost:1/?code=x' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))
    await screen.findByRole('alert')

    fireEvent.change(relayInput(), { target: { value: 'http://127.0.0.1:4321/?code=one-time' } })

    expect(relayInput()).toHaveAttribute('aria-invalid', 'false')
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })

  it('delivers a valid address, confirms it, and empties the field', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: '  http://127.0.0.1:4321/?code=one-time  ' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))

    await waitFor(() => expect(mcpOAuthRelay).toHaveBeenCalledWith('notion', 'http://127.0.0.1:4321/?code=one-time'))
    expect(await screen.findByText('Return address delivered. Checking the connection…')).toBeInTheDocument()
    expect(relayInput()).toHaveValue('')
  })

  it('accepts Enter as the submit gesture', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: 'http://[::1]:4321/callback?code=one-time' } })
    fireEvent.keyDown(relayInput(), { key: 'Enter' })

    await waitFor(() => expect(mcpOAuthRelay).toHaveBeenCalledWith('notion', 'http://[::1]:4321/callback?code=one-time'))
  })

  it('leaves other keys to the input', async () => {
    mcpServers.mockResolvedValue(waiting)
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: 'http://127.0.0.1:4321/?code=one-time' } })
    fireEvent.keyDown(relayInput(), { key: 'a' })

    expect(mcpOAuthRelay).not.toHaveBeenCalled()
  })

  it('keeps the address in the field when delivery fails, so it can be retried', async () => {
    mcpServers.mockResolvedValue(waiting)
    mcpOAuthRelay.mockRejectedValue(new Error('relay refused'))
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: 'http://127.0.0.1:4321/?code=one-time' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))

    expect(await screen.findByRole('alert')).toHaveTextContent('Couldn\'t finish this action. relay refused')
    expect(relayInput()).toHaveValue('http://127.0.0.1:4321/?code=one-time')
  })

  it('names the card\'s own next step when the approval behind the address is spent', async () => {
    const message = 'the approval this return address belongs to is no longer live'
    mcpServers.mockResolvedValue(waiting)
    mcpOAuthRelay.mockRejectedValue(
      new ApiError(409, message, JSON.stringify({ error: message, code: 'approval_superseded' })),
    )
    mount()
    const input = await waitFor(relayInput)

    fireEvent.change(input, { target: { value: 'http://127.0.0.1:4321/?code=one-time' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))

    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('This approval is no longer active. Cancel, then connect again to start a new one.')
    expect(alert).not.toHaveTextContent("Couldn't finish this action")
    expect(alert).not.toHaveTextContent(message)
    // The Cancel the message names is on the card, and the spent address is gone.
    expect(within(card('notion')).getByRole('button', { name: 'Cancel' })).toBeEnabled()
    expect(relayInput()).toHaveValue('')
  })

  it('cannot be submitted while empty, and shows the sending label in flight', async () => {
    const pending = deferred<{ ok: boolean }>()
    mcpServers.mockResolvedValue(waiting)
    mcpOAuthRelay.mockReturnValue(pending.promise)
    mount()
    const input = await waitFor(relayInput)
    expect(within(card('notion')).getByRole('button', { name: 'Complete' })).toBeDisabled()

    fireEvent.change(input, { target: { value: 'http://127.0.0.1:4321/?code=one-time' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))

    // In flight the button stays FOCUSABLE (aria-disabled, not disabled) and the
    // address field stays in the tab order (readOnly, not disabled), so a
    // keyboard user who submitted it is not dropped to the page body (#32995);
    // the press/Enter guards refuse a re-submit. Focus retention itself is
    // asserted in ConnectionsPage.busyFocus.test.tsx.
    const sending = await screen.findByRole('button', { name: 'Sending…' })
    expect(sending).not.toBeDisabled()
    expect(sending).toHaveAttribute('aria-disabled', 'true')
    expect(relayInput()).not.toBeDisabled()
    expect(relayInput()).toHaveAttribute('readonly')

    pending.resolve({ ok: true })
    await waitFor(() => expect(relayInput()).not.toHaveAttribute('readonly'))
  })

  it('replaces the delivered line with the failure and leaves waiting when a reloaded attempt fails', async () => {
    // After a reload the waiting card comes from the status feed alone, so this tab
    // holds no wait of its own. The delivered line must still give way to the verdict.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'waiting', oauth_url: 'https://example.com/approve', token: 'tokA',
    })
    mount()
    await waitFor(() => within(card('notion')).getByRole('link', { name: /Re-open approval/ }))

    fireEvent.change(relayInput(), { target: { value: 'http://127.0.0.1:4321/?code=bogus' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))
    expect(await screen.findByText('Return address delivered. Checking the connection…')).toBeInTheDocument()

    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_sign_in_rejected', token: 'tokA',
    })
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false }],
    })

    await waitFor(
      () => expect(within(card('notion')).getByRole('alert'))
        .toHaveTextContent('Couldn\'t finish this action. The provider did not accept the sign-in. Connect again.'),
      { timeout: 8000 },
    )
    expect(screen.queryByText('Return address delivered. Checking the connection…')).toBeNull()
    // The status feed's next poll is 30s away; the failure must not wait for it.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
  }, 15000)

  it('shows a chat banner sign-in failing after its return address is relayed', async () => {
    // No mint here: the chat banner owns this sign-in and is patched in place (same ts)
    // with its verdict, so relaying must not fence that banner off behind a wait.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    const { store } = mount({ chat: { messages: [banner('notion', { oauth_url: 'https://notion.example/authorize?x=1' })] } })
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.change(relayInput(), { target: { value: 'http://127.0.0.1:4321/?code=bogus' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))
    expect(await screen.findByText('Return address delivered. Checking the connection…')).toBeInTheDocument()

    act(() => {
      store.dispatch(replaceMessages([banner('notion', { oauth_url: 'https://notion.example/authorize?x=1', failed: true })]))
    })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
  })

  it('shows a chat banner sign-in failing when the card also has a waiting mint', async () => {
    // The banner's URL outranks the mint's, so the return address reaches the banner's
    // listener and the banner, not the unrelated mint, carries the verdict.
    const bannerUrl = 'https://notion.example/authorize?x=1'
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'waiting', oauth_url: 'https://example.com/approve', token: 'tokA',
    })
    const { store } = mount()
    const approval = () => within(card('notion')).getByRole('link', { name: /Re-open approval/ })
    await waitFor(() => expect(approval()).toHaveAttribute('href', 'https://example.com/approve'))
    act(() => {
      store.dispatch(replaceMessages([banner('notion', { oauth_url: bannerUrl })]))
    })
    await waitFor(() => expect(approval()).toHaveAttribute('href', bannerUrl))

    fireEvent.change(relayInput(), { target: { value: 'http://127.0.0.1:4321/?code=bogus' } })
    fireEvent.click(within(card('notion')).getByRole('button', { name: 'Complete' }))
    expect(await screen.findByText('Return address delivered. Checking the connection…')).toBeInTheDocument()

    act(() => {
      store.dispatch(replaceMessages([banner('notion', { oauth_url: bannerUrl, failed: true })]))
    })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
  })
})

describe('the authorization status feed', () => {
  it('disposes the backend mint when a new connect is cancelled, and still uninstalls', async () => {
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    // The mint's process, listener and spec are released by the backend...
    await waitFor(() => expect(connectionsCancel).toHaveBeenCalledWith('notion', 'tok1'))
    // ...and the entry this connect created is still removed, unchanged.
    await waitFor(() => expect(mcpApply).toHaveBeenCalledWith([{ name: 'notion', uninstall: true }]))
    expect(connectionsDisconnect).not.toHaveBeenCalled()
  })

  it('disposes the mint on a cancelled reconnect without destroying the entry', async () => {
    mcpServers.mockResolvedValue([server({ status: 'error', enabled: true })])
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: /Reconnect/ })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    // This is what main leaked: a cancelled reconnect dropped only the local wait
    // and left the mint held to its TTL.
    await waitFor(() => expect(connectionsCancel).toHaveBeenCalledWith('notion', 'tok1'))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
    expect(connectionsDisconnect).not.toHaveBeenCalled()
  })

  it('leaves the waiting card when an older chat banner was holding it open', async () => {
    // The reported bug: no attempt from this tab, just an installed entry the
    // probe has no verdict on and a stale chat Authorize banner with a URL.
    // Cancel cleared nothing that mattered, so the card never changed.
    mcpServers.mockResolvedValue([server({ status: 'unknown' })])
    mount({ chat: { messages: [banner('notion', { oauth_url: 'https://notion.example/authorize?x=1' })] } })
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
    expect(within(card('notion')).queryByRole('link', { name: /Re-open approval/ })).not.toBeInTheDocument()
    // Nothing this tab started, so nothing to uninstall.
    expect(mcpApply).not.toHaveBeenCalled()
  })

  it('shows connected when consent completes on the chat banner after Cancel', async () => {
    // The chat Authorize link stays clickable after Cancel. Completing consent
    // there patches the SAME banner in place (same ts) to completed, so the
    // Cancel fence must not swallow its terminal state.
    mcpServers.mockResolvedValue([server({ status: 'unknown' })])
    const { store } = mount({ chat: { messages: [banner('notion', { oauth_url: 'https://notion.example/authorize?x=1' })] } })
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))

    act(() => {
      store.dispatch(replaceMessages([banner('notion', { oauth_url: 'https://notion.example/authorize?x=1', completed: true })]))
    })

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
  })

  it('shows connected when an open chat consent completes after a failed check', async () => {
    // The banner was still open when the Connect began, so completing it later
    // is a new consent, not the old completion a failed check keeps fenced.
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_grant_unproven', token: 'tok1',
    })
    const open = { oauth_url: 'https://notion.example/authorize?x=1' }
    const { store } = mount({ chat: { messages: [banner('notion', open)] } })

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent('The saved sign-in could not be confirmed.')
      expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    })

    act(() => {
      store.dispatch(replaceMessages([banner('notion', { ...open, completed: true })]))
    })
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))

    // That consent cleared the failed check: the card stays Connected once the
    // banner leaves the transcript window.
    act(() => {
      store.dispatch(replaceMessages([]))
    })
    expect(card('notion')).toHaveAttribute('data-state', 'connected')
  })

  it('keeps an older completed banner off the badge after a failed check', async () => {
    // The attempt saw a newer OPEN banner; an older completed one surfacing
    // later (its newer sibling's chat closed) is no new consent.
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_grant_unproven', token: 'tok1',
    })
    const older = banner('notion', { completed: true }, '2026-03-04T09:00:00.000Z')
    const newerOpen = banner('notion', { oauth_url: 'https://notion.example/authorize?x=1' }, '2026-03-04T11:00:00.000Z')
    const { store } = mount({ chat: { messages: [older, newerOpen] } })

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))

    act(() => {
      store.dispatch(replaceMessages([older]))
    })
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
  })

  it('keeps the fenced completed banner off the badge when a newer one came mid-attempt', async () => {
    // The attempt was fenced on an already completed banner; a newer open banner
    // arriving before the failure must not make that old completion look new.
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    const done = banner('notion', { completed: true }, '2026-03-04T09:00:00.000Z')
    const { store } = mount({ chat: { messages: [done] } })

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    act(() => {
      store.dispatch(replaceMessages([
        done, banner('notion', { oauth_url: 'https://notion.example/authorize?x=1' }, '2026-03-04T11:00:00.000Z'),
      ]))
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_grant_unproven', token: 'tok1',
    })
    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
      'The saved sign-in could not be confirmed.',
    ), { timeout: 8000 })

    act(() => {
      store.dispatch(replaceMessages([done]))
    })
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
  })

  it('a failed dispose never blocks the local cancel', async () => {
    connectionsCancel.mockRejectedValue(new Error('gateway down'))
    mcpServers.mockResolvedValue([server({ status: 'error', enabled: true })])
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: /Reconnect/ })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
  })

  /**
   * Disposal waits on a child process shutdown, bounded only by the gateway's
   * ~10s shutdown timeout. Awaiting it would leave Cancel un-actioned and
   * re-clickable for that whole window, so the local withdrawal must not depend
   * on the dispose settling at all.
   */
  it('completes a reconnect cancel while the backend dispose is still in flight', async () => {
    const hanging = deferred<{ ok: boolean }>()
    connectionsCancel.mockReturnValue(hanging.promise)
    mcpServers.mockResolvedValue([server({ status: 'error', enabled: true })])
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: /Reconnect/ })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    // Never resolved: the local wait clears anyway, and the token still travelled.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
    expect(connectionsCancel).toHaveBeenCalledWith('notion', 'tok1')
    expect(connectionsDisconnect).not.toHaveBeenCalled()
  })

  it('uninstalls a cancelled new connect while the backend dispose is still in flight', async () => {
    const hanging = deferred<{ ok: boolean }>()
    connectionsCancel.mockReturnValue(hanging.promise)
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    // The uninstall must not wait on the dispose either.
    await waitFor(() => expect(mcpApply).toHaveBeenCalledWith([{ name: 'notion', uninstall: true }]))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-connected'))
  })

  it('a failed uninstall after cancel never strands the waiting card', async () => {
    // The mint dies with the Cancel click, so if the wait outlived a rejected
    // uninstall no outcome could ever clear it -- the card would show a waiting
    // state with no live flow behind it. The wait must clear unconditionally.
    let installed = false
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => (installed ? [server({ status: 'error' })] : []))
    mcpProbe.mockImplementation(async () => (installed ? [server({ status: 'error' })] : []))
    mount()
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    mcpApply.mockRejectedValue(new Error('uninstall failed'))
    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    await waitFor(() => expect(mcpApply).toHaveBeenCalledWith([{ name: 'notion', uninstall: true }]))
    // The entry is still installed (uninstall failed) and reports an error --
    // the honest card -- but the dead wait state is gone.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))
  })

  it('renders the connected-since time the status feed reports', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion',
        status: 'connected',
        grantPresent: true,
        connectedSince: '2026-03-04T10:00:00Z',
      }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    // The row appears only because a source-backed timestamp exists; nothing is
    // fabricated at render time.
    await waitFor(() => expect(within(card('notion')).getByText(/Connected since/i)).toBeInTheDocument())
  })

  it('omits connected-since when no date is recorded for a connected grant', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    expect(within(card('notion')).queryByText(/Connected since/i)).not.toBeInTheDocument()
  })

  it('shows a proactive shared-grant note when the grant is shared', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion',
        status: 'connected',
        grantPresent: true,
        grantSharedWith: ['atlassian'],
      }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    // The sharer fact and the disconnect/reconnect caveat BOTH ride in the one
    // Disconnect-side caveat tip (connection-card-caveat-tip), never an
    // always-visible band: nothing shared-grant renders inline until the tip
    // is opened.
    expect(within(card('notion')).queryByText(/shares its stored authorization/i)).not.toBeInTheDocument()
    const icon = await waitFor(() =>
      within(card('notion')).getByRole('button', { name: 'Notion shared sign-in' }),
    )
    fireEvent.mouseEnter(icon)
    const bubble = screen.getByRole('tooltip')
    // #26890: the card is already connected, so the tip names the Disconnect
    // it qualifies, never the pre-connect "Before you connect".
    expect(within(bubble).getByText('Before you disconnect')).toBeInTheDocument()
    expect(within(bubble).queryByText('Before you connect')).not.toBeInTheDocument()
    expect(bubble).toHaveTextContent(/shares its stored authorization with: atlassian/i)
    // and the caveat about what Disconnect does, in the same bubble
    expect(bubble).toHaveTextContent(/reconnecting reuses it/i)
  })

  it('lists every sharer as a locale list, not an English comma join', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion',
        status: 'connected',
        grantPresent: true,
        grantSharedWith: ['atlassian', 'linear', 'jira'],
      }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    fireEvent.mouseEnter(await waitFor(() =>
      within(card('notion')).getByRole('button', { name: 'Notion shared sign-in' }),
    ))
    expect(screen.getByRole('tooltip')).toHaveTextContent(
      'shares its stored authorization with: atlassian, linear, and jira.',
    )
  })

  it('joins the shared-grant sentences the way the language does, with no space after 。 in Japanese', async () => {
    const { i18nT } = await import('../i18n/t')
    await i18next.changeLanguage('ja')
    try {
      mcpServers.mockResolvedValue([server({ status: 'ok' })])
      connectionsStatus.mockResolvedValue({
        schema_version: 1,
        connections: [{ slug: 'notion', status: 'connected', grantPresent: true, grantSharedWith: ['atlassian'] }],
      })
      mount()

      await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
      fireEvent.mouseEnter(await waitFor(() =>
        within(card('notion')).getByRole('button', {
          name: i18nT('pages.connectionsPage.shared_signin_for_provider', { provider: 'Notion' }),
        }),
      ))
      const fact = i18nT('pages.connectionsPage.grant_shared_fact', { names: 'atlassian' })
      const caveat = i18nT('pages.connectionsPage.grant_shared_caveat')
      expect(fact.endsWith('。')).toBe(true)
      expect(screen.getByRole('tooltip').textContent).toContain(fact + caveat)
    } finally {
      await i18next.changeLanguage('en')
    }
  })

  it('hedges the shared-grant note when the census is incomplete', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion',
        status: 'connected',
        grantPresent: true,
        grantSharedUnconfirmed: true,
      }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    const icon = await waitFor(() =>
      within(card('notion')).getByRole('button', { name: 'Notion shared sign-in' }),
    )
    fireEvent.mouseEnter(icon)
    const bubble = screen.getByRole('tooltip')
    expect(within(bubble).getByText('Before you disconnect')).toBeInTheDocument()
    expect(bubble).toHaveTextContent(/could not be read to confirm/i)
  })

  it('shows no shared-grant tip for a solely-owned connected grant', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    expect(within(card('notion')).queryByText(/shares its stored authorization/i)).not.toBeInTheDocument()
    // No sharer and no hedge: the Disconnect-side caveat triangle is absent too.
    expect(within(card('notion')).queryByRole('button', { name: 'Notion shared sign-in' })).not.toBeInTheDocument()
  })

  it('cancel escapes the waiting card even while the poll cached awaiting_consent', async () => {
    // The refresh-mid-consent state: no per-tab wait survives a reload, so the
    // waiting card here comes entirely from the backend's awaiting_consent
    // verdict -- and Cancel must not appear broken because the status poll
    // cached that verdict for up to 30 seconds.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    mcpProbe.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    // From here the backend truth is "flow disposed": the re-fetch that the
    // cancel triggers must land on the fresh verdict, not the cached one.
    connectionsStatus.mockClear()
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false }],
    })
    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

    await waitFor(() => expect(connectionsCancel).toHaveBeenCalledWith('notion', undefined))
    // Immediately out of waiting (optimistic drop of the stale cached verdict)...
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
    // ...and the authorization feed re-fetched rather than waiting out the poll.
    await waitFor(() => expect(connectionsStatus).toHaveBeenCalled())
  })

  it('keeps the approval link of a flow a sibling tab starts after this tab cancelled', async () => {
    // Cancel fences the chat banner it dismissed, never the mint feed: a later
    // flow from another tab is live, and this tab must still offer its URL.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    mcpProbe.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    const { queryClient } = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false }],
    })
    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))

    // Another tab starts a fresh flow: the backend reports it in flight again
    // and the mint row carries a new token and URL.
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'waiting', token: 'tok-sibling', oauth_url: 'https://notion.example/authorize?sibling=1',
    })
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    await queryClient.invalidateQueries({ queryKey: ['connections-status'] })

    const link = await waitFor(() => within(card('notion')).getByRole('link', { name: /Re-open approval/ }))
    expect(link).toHaveAttribute('href', 'https://notion.example/authorize?sibling=1')
  })

  it('a stale in-flight status fetch cannot re-render waiting after cancel', async () => {
    // The fence under test: a 30s poll already in flight at click time was
    // fetched BEFORE the cancel. Unfenced, its resolution would land after the
    // optimistic drop and repopulate the stale awaiting_consent verdict.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    mcpProbe.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    const { queryClient } = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    // Put a PRE-CANCEL fetch in flight, then make every later fetch (the
    // settlement invalidation) return the post-dispose truth.
    const stale = deferred<{ schema_version: number; connections: unknown[] }>()
    connectionsStatus.mockReturnValueOnce(stale.promise).mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false }],
    })
    void queryClient.invalidateQueries({ queryKey: ['connections-status'] })

    fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))

    // The stale response arrives late; the fence cancelled its query, so it
    // must be discarded rather than resurrecting the waiting card.
    stale.resolve({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    // flake-ok: pre-existing sleep barrier, moved verbatim; tracked for a de-flake pass
    // nosemgrep: semgrep.kirocrew.test-promise-sleep -- pre-existing sleep barrier, moved verbatim; tracked for a de-flake pass
    await new Promise(resolve => setTimeout(resolve, 50))
    expect(card('notion')).not.toHaveAttribute('data-state', 'waiting-for-approval')
  })

  it('a reload mid-consent still loads the approval URL from the live mint', async () => {
    // The refresh-survival gap both review lanes flagged: after a reload the
    // per-tab wait map is empty, so if the mint poll keyed off it alone the
    // waiting card would render with no approval link and copy telling the
    // user to start a flow that is already running. The backend's
    // awaiting_consent verdict must feed the poll too.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    mcpProbe.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion',
      state: 'waiting',
      oauth_url: 'https://example.com/approve',
    })
    mount()

    // No Connect click in this tab -- the waiting card and its link come
    // entirely from backend state.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
    const link = await waitFor(() =>
      within(card('notion')).getByRole('link', { name: /Re-open approval/ }),
    )
    expect(link).toHaveAttribute('href', 'https://example.com/approve')
  })

  it('downgrades a cached-ok card when the grant is confirmed absent', async () => {
    // The reachability probe is cached, so `ok` outlives revocation: the fresher
    // authorization fact (a CONFIRMED absent grant) must win over the stale badge.
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'not_connected', grantPresent: false }],
    })
    mount()

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
    // The verdict is CONFIRMED at this render, so the copy must name the held
    // fact ("is not authorized"), not hedge that it cannot see the
    // authorization -- the hedge misdirects the reauthorize decision this card
    // exists to serve.
    expect(within(card('notion')).getByText(/is not authorized/)).toBeInTheDocument()
    expect(within(card('notion')).queryByText(/cannot see the authorization/)).toBeNull()
  })

  it('a failing status feed leaves the reachability-derived card intact', async () => {
    connectionsStatus.mockRejectedValue(new Error('status unavailable'))
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    mount()

    // No grant fact available -> the honest pre-status verdict, not a claim.
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
    // ...and with the verdict indeterminate, the HEDGE is the honest copy:
    // claiming "is not authorized" here would assert a fact nobody holds.
    expect(within(card('notion')).getByText(/can't check it/)).toBeInTheDocument()
    expect(within(card('notion')).queryByText(/is not authorized/)).toBeNull()
  })
})

// Connect opens the approval tab. The requirement is that one click lands the
// user on the provider's consent page; the "Re-open approval" link is the
// recovery path for a tab the browser refused, not the primary route. What makes
// it delicate is the ordering: POST /api/connections/mint answers BEFORE the URL
// exists, so the tab has to be opened by the click -- while the user activation
// is still current -- and filled when the poll produces a URL.
//
// `window.open` is swapped by hand rather than with vi.spyOn so the restore is
// guaranteed by try/finally even when an assertion throws: a leaked stub would
// silently change every test that ran after it.
describe('the approval tab', () => {
  type FakeTab = { closed: boolean; location: { href: string }; close: () => void }

  const fakeTab = () => {
    const body = { style: '', text: '', setAttribute: (_: string, v: string) => { body.style = v } }
    const tab = {
      closed: false,
      location: { href: '' },
      closeCalls: 0,
      // Only the surface the card touches: a body it can style and fill, and a
      // title. Deliberately not a real DOM -- the assertion is that the card
      // writes TEXT rather than markup, which a string field states plainly.
      document: {
        title: '',
        get body() {
          return {
            setAttribute: body.setAttribute,
            set textContent(v: string) { body.text = v },
            get textContent() { return body.text },
          }
        },
      },
      body,
      close() {
        tab.closeCalls += 1
        tab.closed = true
      },
    }
    return tab
  }

  const withOpen = async (
    tab: FakeTab | ReturnType<typeof fakeTab> | null,
    body: (calls: unknown[][]) => Promise<void>,
  ): Promise<void> => {
    const original = window.open
    const calls: unknown[][] = []
    window.open = ((...args: unknown[]) => {
      calls.push(args)
      return tab as unknown as Window
    }) as typeof window.open
    try {
      await body(calls)
    } finally {
      window.open = original
    }
  }

  const clickConnect = async () => {
    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))
  }

  it('opens the tab on the click, before any URL exists', async () => {
    // The mint stays in `minting`, so no URL is available at any point here: the
    // tab must still have been opened, which is the whole popup-blocker fix.
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    await withOpen(fakeTab(), async calls => {
      mount()
      await clickConnect()

      await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('notion'))
      expect(calls).toEqual([['', '_blank']])
    })
  })

  it('sends the approval URL to the tab the click opened', async () => {
    const minted = 'https://mcp.notion.com/authorize?state=minted'
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: minted })
    const tab = fakeTab()
    await withOpen(tab, async () => {
      mount()
      await clickConnect()

      await waitFor(() => expect(tab.location.href).toBe(minted))
      // ...and the heading may now say the browser page exists, because it does.
      expect(within(card('notion')).getByText(/Finish approving in your browser/)).toBeInTheDocument()
    })
  })

  it('leaves the link as the way in when the browser refuses the tab', async () => {
    const minted = 'https://mcp.notion.com/authorize?state=blocked'
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: minted })
    // A blocked popup is a null handle, not a throw.
    await withOpen(null, async () => {
      mount()
      await clickConnect()

      const link = await waitFor(() =>
        within(card('notion')).getByRole('link', { name: /Re-open approval/ }),
      )
      expect(link).toHaveAttribute('href', minted)
      // No tab was granted, so the heading must NOT claim a browser page is open.
      // Asserted as an absence on purpose: the neutral heading shares its wording
      // with the state badge, so a positive match would not tell them apart.
      expect(within(card('notion')).queryByText(/Finish approving in your browser/)).toBeNull()
    })
  })

  it('reclaims the blank tab when the attempt fails', async () => {
    connectionsMint.mockRejectedValue(new Error('mint refused'))
    const tab = fakeTab()
    await withOpen(tab, async () => {
      mount()
      await clickConnect()

      // The mint never starts, so no URL will ever arrive: leaving the blank tab
      // open would make the user close it by hand.
      await waitFor(() => expect(screen.getByText(/mint refused/)).toBeInTheDocument())
      await waitFor(() => expect(tab.closeCalls).toBe(1))
    })
  })

  it('drops a tab the user closed instead of reopening it', async () => {
    const minted = 'https://mcp.notion.com/authorize?state=closed'
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'waiting', oauth_url: minted })
    const tab = fakeTab()
    await withOpen(tab, async () => {
      mount()
      await clickConnect()
      // Simulate the user closing the placeholder before the URL landed. Racing
      // the poll would make this flaky, so close it and assert on the end state:
      // whatever the ordering, the card must never resurrect a closed window.
      tab.closed = true

      const link = await waitFor(() =>
        within(card('notion')).getByRole('link', { name: /Re-open approval/ }),
      )
      expect(link).toHaveAttribute('href', minted)
    })
  })

  it('tells the user what the blank tab is for while the mint polls', async () => {
    // The mint stays in `minting`, which is the whole poll window: a tab left on a
    // bare about:blank for those seconds reads as a failure of the click.
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    const tab = fakeTab()
    await withOpen(tab, async () => {
      mount()
      await clickConnect()

      await waitFor(() => expect(tab.body.text).toBe('Connecting…'))
      expect(tab.document.title).toBe('Connecting…')
      // Written as text, never markup, so a translated string cannot become nodes.
      expect(tab.body.text).not.toMatch(/[<>]/)
      // And laid out without hardcoded colours, so it cannot clash with the theme.
      expect(tab.body.style).toContain('color-scheme:light dark')
    })
  })

  it('never claims an open browser page while the tab stands refused', async () => {
    // The refused-tab case during the POLL is the gap a boolean gated on
    // `oauth.minted` could not express: minted is still false here, so the card
    // used to tell a blocked-popup user to finish in a browser page they never
    // got -- the same false claim this change set out to remove.
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    await withOpen(null, async () => {
      mount()
      await clickConnect()

      await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))
      expect(within(card('notion')).queryByText(/Finish approving in your browser/)).toBeNull()
    })
  })

  it('takes the blank tab back when the user cancels mid-mint', async () => {
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    const tab = fakeTab()
    await withOpen(tab, async () => {
      mount()
      await clickConnect()
      await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

      fireEvent.click(within(card('notion')).getByRole('button', { name: /Cancel/ }))

      // Cancel ends the attempt, so no URL is ever coming. Leaving the tab open
      // also left the ref stale, and the NEXT Connect click then overwrote it and
      // orphaned this tab for good -- so the ref being cleared is the half that
      // matters beyond tidiness.
      await waitFor(() => expect(tab.closeCalls).toBe(1))
    })
  })

  it('opens the tab for Reconnect too, not just Connect', async () => {
    // Reconnect and Authorize run the IDENTICAL mint-and-poll path through
    // `onReconnect`. Wiring the tab to the Connect button alone left two of the
    // card's three mint-starting buttons opening nothing at all.
    mcpServers.mockResolvedValue([server({ status: 'error', error: 'invalid_grant' })])
    connectionsMintState.mockResolvedValue({ slug: 'notion', state: 'minting' })
    await withOpen(fakeTab(), async calls => {
      mount()
      await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'needs-attention'))

      fireEvent.click(within(card('notion')).getByRole('button', { name: /Reconnect/ }))

      await waitFor(() => expect(connectionsMint).toHaveBeenCalledWith('notion'))
      expect(calls).toEqual([['', '_blank']])
    })
  })

  // NOT pinned here, deliberately, and stated rather than faked: the stale-outcome
  // path (a granted tab whose attempt ended, leaving `clickTab` at `open` so a
  // LATER mint re-made the browser-page claim) is only observable when the card
  // re-enters `waiting-for-approval` WITHOUT a click, because a second click sets
  // the outcome explicitly and masks it. This harness could not produce that
  // second entry in the same mount: once a URL is published the card holds the
  // waiting state through `expired`, and a fresh mount resets the state under
  // test. Driving it would need a seeded gateway-published banner arriving after a
  // completed click attempt. The fix itself is a two-line reordering -- the reset
  // moved above the ref guard, since delivery nulls the ref -- reviewed against
  // the trace that found it.
})
