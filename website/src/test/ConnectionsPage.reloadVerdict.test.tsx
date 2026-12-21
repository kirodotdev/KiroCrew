// The Connections card's verdict when this tab holds no wait of its own: a tab
// that reloaded during a Connect, and a card folded before the status feed's
// first answer. The api mock and the OAuthAppPanel stub follow
// ConnectionsPage.coverage.connect.test.tsx; the fixtures are in
// ConnectionsPage.coverageTestUtils.tsx.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, waitFor, within } from '@testing-library/react'

const mcpServers = vi.fn()
const mcpProbe = vi.fn()
const mcpCustomAdd = vi.fn()
const connectionsMint = vi.fn()
const connectionsMintState = vi.fn()
const connectionsStatus = vi.fn()

vi.mock('../api/client', () => ({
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
    mcpCustomAdd: (...a: unknown[]) => mcpCustomAdd(...a),
    connectionsMint: (...a: unknown[]) => connectionsMint(...a),
    connectionsMintState: (...a: unknown[]) => connectionsMintState(...a),
    connectionsPremint: () => Promise.resolve({ ok: true, preminting: [] }),
    connectionsStatus: (...a: unknown[]) => connectionsStatus(...a),
    connectionsAppManifests: () => Promise.resolve({ schema_version: 1, apps: {} }),
  },
}))

vi.mock('../pages/connections/OAuthAppPanel', async () => ({
  OAuthDraftsContext: (await vi.importActual<typeof import('react')>('react')).createContext<(slug: string, dirty: boolean) => void>(() => {}),
  OAuthClientWrittenContext: (await vi.importActual<typeof import('react')>('react')).createContext<(slugs: string[]) => void>(() => {}),
  OAuthDraftValuesContext: (await vi.importActual<typeof import('react')>('react')).createContext({ get: () => undefined, set: () => {} }),
  OAuthAppPanel: ({ settingSlug }: { settingSlug: string }) => <div data-testid={`oauth-app-${settingSlug}`} />,
}))

import { server, mount, card, deferred } from './ConnectionsPage.coverageTestUtils'
// At module scope: the first load of every catalog takes seconds.
import '../i18n/all'

beforeEach(() => {
  mcpServers.mockReset().mockResolvedValue([])
  mcpProbe.mockReset().mockResolvedValue([])
  mcpCustomAdd.mockReset().mockResolvedValue({ ok: true, added: [], enabled: true })
  connectionsMint.mockReset().mockResolvedValue({ ok: true, slug: 'notion', state: 'minting', token: 'tok1' })
  connectionsMintState.mockReset().mockResolvedValue({ slug: 'notion', state: 'minting', token: 'tok1' })
  connectionsStatus.mockReset().mockResolvedValue({ schema_version: 1, connections: [] })
})

describe('a Connect this tab did not start', () => {
  it('shows why it failed after a reload during the mint', async () => {
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'waiting', token: 'tok1', oauth_url: 'https://example.com/approve',
    })
    const { queryClient } = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    // The mint ends while the page holds no wait of its own.
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_timeouterror', token: 'tok1',
    })
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'not_connected', grantPresent: false, mintFailure: 'mint_timeouterror',
      }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. Authorization setup timed out before an approval address was ready. Try connecting again.",
      )
    })
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
  })

  it('names the busy callback port after a reload during the mint', async () => {
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'waiting', token: 'tok1', oauth_url: 'https://example.com/approve',
    })
    const { queryClient } = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'crew_oauth_callback_port_busy', port: 48101, token: 'tok1',
    })
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'not_connected', grantPresent: false,
        mintFailure: 'crew_oauth_callback_port_busy', mintFailurePort: 48101,
      }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. Sign-in could not open local port 48101. Another program is using it, or Windows has reserved it. Close that program, or on Windows check the reserved ranges with netsh interface ipv4 show excludedportrange protocol=tcp (and ipv6). Then connect again.",
      )
    })
  })

  it('fences the grant files a failed check left on disk after a reload', async () => {
    // A Reconnect over grant files already on disk: the row reads connected for
    // the whole mint, and only `mintInFlight` says the mint is running.
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true, mintInFlight: true }],
    })
    const { queryClient } = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))

    // The check disproved the stored grant, whose files stay on disk.
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'connected', grantPresent: true, mintFailure: 'mint_grant_unproven',
      }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. The saved sign-in could not be confirmed. Try connecting again.",
      )
    })
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
  })

  it('keeps an ok probe off Connected once a failed check fenced the grant after a reload', async () => {
    // A probe that answers ok needs no grant, so only the failed check says no.
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true, mintInFlight: true }],
    })
    const { queryClient } = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))

    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'connected', grantPresent: true, mintFailure: 'mint_grant_unproven',
      }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. The saved sign-in could not be confirmed. Try connecting again.",
      )
    })
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
  })

  it('polls the mint of a Reconnect the feed reports only through mintInFlight', async () => {
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true, mintInFlight: true }],
    })
    mount()
    await waitFor(() => expect(connectionsMintState).toHaveBeenCalledWith('notion'))
  })

  it('shows why it failed when the first status read after the reload failed', async () => {
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    // The first read fails, and this client does not retry it.
    connectionsStatus.mockRejectedValue(new Error('status unavailable'))
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'waiting', token: 'tok1', oauth_url: 'https://example.com/approve',
    })
    const { queryClient } = mount()
    await waitFor(() => expect(queryClient.getQueryState(['connections-status'])?.status).toBe('error'))

    // A later read succeeds and finds the Connect still in flight.
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'awaiting_consent', grantPresent: false, mintInFlight: true }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'waiting-for-approval'))

    // The mint then fails.
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_timeouterror', token: 'tok1',
    })
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'not_connected', grantPresent: false, mintFailure: 'mint_timeouterror',
      }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))

    await waitFor(() => {
      expect(within(card('notion')).getByRole('alert')).toHaveTextContent(
        "Couldn't finish this action. Authorization setup timed out before an approval address was ready. Try connecting again.",
      )
    })
  })

  it('does not replay a failure that ended before the page loaded', async () => {
    mcpServers.mockResolvedValue([server({ status: 'needs_auth' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'not_connected', grantPresent: false, mintFailure: 'mint_timeouterror',
      }],
    })
    mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
    expect(within(card('notion')).queryByRole('alert')).toBeNull()
  })
})

describe('before the status feed answers', () => {
  const gmailOk = () => server({ name: 'gmail', url: 'https://gmailmcp.googleapis.com/mcp/v1', status: 'ok' })

  it('shows a pre-registered card as not yet verified, never Connected, on a probe that needs no grant', async () => {
    // Google's servers answer tools/list without credentials, so the probe reads ok.
    mcpServers.mockResolvedValue([gmailOk()])
    const feed = deferred<{ schema_version: number; connections: unknown[] }>()
    connectionsStatus.mockReturnValue(feed.promise)
    mount()
    await waitFor(() => expect(card('gmail')).toHaveAttribute('data-state', 'not-verified'))
    expect(within(card('gmail')).getByText(/can't check it/)).toBeInTheDocument()

    await act(async () => {
      feed.resolve({
        schema_version: 1,
        connections: [{ slug: 'gmail', status: 'connected', grantPresent: true }],
      })
      await feed.promise
    })
    await waitFor(() => expect(card('gmail')).toHaveAttribute('data-state', 'connected'))
  })

  it('does not hold a pre-registered card open while its grant is not yet known', async () => {
    mcpServers.mockResolvedValue([
      server({ name: 'github', url: 'https://api.githubcopilot.com/mcp/', status: 'ok' }),
    ])
    connectionsStatus.mockReturnValue(deferred<{ schema_version: number; connections: unknown[] }>().promise)
    mount()
    const github = await waitFor(() => {
      const el = document.getElementById('connection-github')
      if (!el) throw new Error('no GitHub card')
      return el
    })
    await waitFor(() => expect(github).toHaveAttribute('data-state', 'not-verified'))
    // Closed, with its own toggle: a forced-open card has none.
    expect(github.querySelector(':scope > header h3 button[aria-expanded="false"]')).not.toBeNull()
  })

  it("shows a card Kiro Crew's own sign-in may hold as not yet verified", async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok', connectionCrewSignIn: true })])
    connectionsStatus.mockReturnValue(deferred<{ schema_version: number; connections: unknown[] }>().promise)
    mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'not-verified'))
  })

  it('keeps a dynamically registered card on its probe reading', async () => {
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockReturnValue(deferred<{ schema_version: number; connections: unknown[] }>().promise)
    mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
  })

  it('folds a pre-registered card as before when the status feed fails', async () => {
    mcpServers.mockResolvedValue([gmailOk()])
    connectionsStatus.mockRejectedValue(new Error('status unavailable'))
    const { queryClient } = mount()
    await waitFor(() => expect(card('gmail')).toHaveAttribute('data-state', 'connected'))

    // A later poll of the still-failing feed: the card stays as on main while it runs.
    let failSecond!: (e: Error) => void
    connectionsStatus.mockReturnValueOnce(new Promise((_, reject) => { failSecond = reject }))
    act(() => { void queryClient.invalidateQueries({ queryKey: ['connections-status'] }) })
    await waitFor(() => expect(queryClient.getQueryState(['connections-status'])?.fetchStatus).toBe('fetching'))
    expect(card('gmail')).toHaveAttribute('data-state', 'connected')

    await act(async () => { failSecond(new Error('status unavailable')) })
    await waitFor(() => expect(queryClient.getQueryState(['connections-status'])?.fetchStatus).toBe('idle'))
    expect(card('gmail')).toHaveAttribute('data-state', 'connected')
  })
})

describe("a failed check's fence", () => {
  const UNPROVEN_LINE = "Couldn't finish this action. The saved sign-in could not be confirmed. Try connecting again."
  const fenced = async () => {
    // A probe that answers ok needs no grant, so only the failed check says no.
    mcpServers.mockResolvedValue([server({ status: 'ok' })])
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true, mintInFlight: true }],
    })
    const mounted = mount()
    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'connected', grantPresent: true, mintFailure: 'mint_grant_unproven',
      }],
    })
    await act(() => mounted.queryClient.invalidateQueries({ queryKey: ['connections-status'] }))
    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent(UNPROVEN_LINE))
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    return mounted
  }

  it('ends when a later status read reports the mint granted, with its failure line', async () => {
    const { queryClient } = await fenced()
    // A sibling tab's Connect ended granted.
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true, mintGranted: true }],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))

    await waitFor(() => expect(card('notion')).toHaveAttribute('data-state', 'connected'))
    expect(within(card('notion')).queryByRole('alert')).toBeNull()
  })

  it('holds when a later read only stops reporting the failure', async () => {
    const { queryClient } = await fenced()
    // A Cancel, an OAuth app change or a restart drops the failed mint; the files stay.
    // The Linear entry is a render-level sign that the page drew this answer.
    expect(card('linear')).not.toHaveAttribute('data-state', 'needs-configuration')
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [
        { slug: 'notion', status: 'connected', grantPresent: true },
        { slug: 'linear', status: 'not_connected', grantPresent: false, needsClientConfig: true },
      ],
    })
    await act(() => queryClient.invalidateQueries({ queryKey: ['connections-status'] }))
    await waitFor(() => expect(card('linear')).toHaveAttribute('data-state', 'needs-configuration'))

    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    expect(within(card('notion')).getByRole('alert')).toHaveTextContent(UNPROVEN_LINE)
  })

  it('holds on a granted answer no status read produced', async () => {
    const { queryClient } = await fenced()
    expect(card('linear')).not.toHaveAttribute('data-state', 'needs-configuration')
    act(() => {
      queryClient.setQueryData(['connections-status'], {
        notion: { slug: 'notion', status: 'connected', grantPresent: true, mintGranted: true },
        linear: { slug: 'linear', status: 'not_connected', grantPresent: false, needsClientConfig: true },
      })
    })
    // The Linear card shows the page drew the rewritten answer.
    await waitFor(() => expect(card('linear')).toHaveAttribute('data-state', 'needs-configuration'))

    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
    expect(within(card('notion')).getByRole('alert')).toHaveTextContent(UNPROVEN_LINE)
  })

  it('keeps the fence on a granted answer read before the failed check', async () => {
    let installed = false
    const installedList = () => (installed ? [server({ status: 'needs_auth' })] : [])
    mcpCustomAdd.mockImplementation(async () => {
      installed = true
      return { ok: true, added: ['notion'], enabled: true }
    })
    mcpServers.mockImplementation(async () => installedList())
    mcpProbe.mockImplementation(async () => installedList())
    // The cached answer still carries an earlier Connect's granted mint.
    connectionsStatus.mockResolvedValueOnce({
      schema_version: 1,
      connections: [{ slug: 'notion', status: 'connected', grantPresent: true, mintGranted: true }],
    })
    // The failed attempt replaced that row: later reads carry no proof.
    connectionsStatus.mockResolvedValue({
      schema_version: 1,
      connections: [{
        slug: 'notion', status: 'connected', grantPresent: true, mintFailure: 'mint_grant_unproven',
      }],
    })
    connectionsMintState.mockResolvedValue({
      slug: 'notion', state: 'failed', reason: 'mint_grant_unproven', token: 'tok1',
    })
    const { queryClient } = mount()
    await waitFor(() => expect(
      queryClient.getQueryData<Record<string, { mintGranted?: boolean }>>(['connections-status'])?.notion?.mintGranted,
    ).toBe(true))

    fireEvent.click(await waitFor(() => within(card('notion')).getByRole('button', { name: 'Connect' })))

    const line = "Couldn't finish this action. The saved sign-in could not be confirmed. Try connecting again."
    await waitFor(() => expect(within(card('notion')).getByRole('alert')).toHaveTextContent(line))
    // The read the failure started has landed, so the stale answer had its chance.
    await waitFor(() => expect(
      queryClient.getQueryData<Record<string, { mintFailure?: string }>>(['connections-status'])?.notion?.mintFailure,
    ).toBe('mint_grant_unproven'))
    expect(within(card('notion')).getByRole('alert')).toHaveTextContent(line)
    expect(card('notion')).toHaveAttribute('data-state', 'not-verified')
  })
})
