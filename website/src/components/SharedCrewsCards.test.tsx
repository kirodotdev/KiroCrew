/**
 * Settings > Remote Crew's Shared Crews cards: hidden until a list is loaded (a
 * 404, a refusal or a failed read shows nothing), the Crews listed with their
 * type (the person's own under My Crews, unless the page lists them there itself;
 * shared ones under Shared with me), an empty state, rows opening
 * through the desktop bridge with the endpoint ID only, and the console link.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, screen, waitFor, within, cleanup } from '@testing-library/react'
import { RELAY_VIEWER_CREWS_KEY } from '../hooks/useRelayViewerCrews'
import userEvent from '@testing-library/user-event'
import { api, ApiError, type RelayCrewEntry } from '../api/client'
import SharedCrewsCards from './SharedCrewsCards'
import { renderWithProviders } from '../test/helpers'
import { KIRO_SIGN_IN_PATH } from '../pages/developer/kiroSignInLink'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'

const crew = (over: Partial<RelayCrewEntry>): RelayCrewEntry => ({
  endpointId: 'ep-1',
  name: 'Platform team',
  crewType: 'TEAM',
  presence: 'CONNECTED',
  relayConnectionStatus: 'CONNECTED',
  crewUrl: 'https://ep-1.relay.example',
  ...over,
})

function withBridge(open = vi.fn(async (_id: string) => ({ ok: true }))) {
  ;(window as { relayCrewAPI?: unknown }).relayCrewAPI = { open }
  return open
}

afterEach(() => {
  cleanup()
  vi.restoreAllMocks()
  vi.useRealTimers()
  vi.mocked(isEmbeddedPane).mockReturnValue(false)
  delete (window as { relayCrewAPI?: unknown }).relayCrewAPI
})

describe('SharedCrewsCards account line', () => {
  const PORTAL = 'https://example-portal.awsapps.example.test/start'

  async function accountLine(account: unknown) {
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})], account } as never)
    renderWithProviders(<SharedCrewsCards />)
    await screen.findAllByTestId('shared-crew-row')
    return screen.queryByTestId('shared-crews-account')?.textContent ?? null
  }

  it.each([
    [{ accountType: 'BuilderId' }, 'Signed in with Builder ID'],
    [{ accountType: 'IamIdentityCenter', startUrl: PORTAL }, 'Signed in with IAM Identity Center · example-portal.awsapps.example.test'],
    [{ accountType: 'SocialGoogle' }, 'Signed in with Google'],
    [{ accountType: 'ExternalIdP' }, 'Signed in with Work account'],
  ])('names the account %j the list was read for', async (account, text) => {
    expect(await accountLine(account)).toBe(text)
  })

  it('leaves the line out when the gateway names no account, or one with no kind', async () => {
    expect(await accountLine(undefined)).toBeNull()
    cleanup()
    expect(await accountLine({ accountType: '' })).toBeNull()
  })

  it('shows no e-mail even if one were sent, and wraps instead of cutting', async () => {
    expect(await accountLine({ accountType: 'BuilderId', email: 'someone@example.test' })).toBe('Signed in with Builder ID')
    expect(screen.getByTestId('shared-crews-account').className).not.toMatch(/\btruncate\b/)
  })
})

describe('SharedCrewsCards', () => {
  it('lists the Crews in a browser too, with no desktop bridge', async () => {
    const spy = vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})] })
    await act(async () => renderWithProviders(<SharedCrewsCards />))
    await waitFor(() => expect(spy).toHaveBeenCalled())
    expect(await screen.findAllByTestId('shared-crew-row')).toHaveLength(1)
  })

  it('renders nothing in a build that keeps the viewer off (the route 404s)', async () => {
    withBridge()
    const spy = vi.spyOn(api, 'relayViewerCrews').mockRejectedValue(new ApiError(404, 'Not Found'))
    const { container, queryClient } = renderWithProviders(<SharedCrewsCards />)
    await waitFor(() => expect(spy).toHaveBeenCalled())
    // The 404 is in the query, so the hook has given its final answer.
    await waitFor(() => expect(queryClient.getQueryState(RELAY_VIEWER_CREWS_KEY)?.status).toBe('error'))
    expect(container).toBeEmptyDOMElement()
  })

  it('reads nothing inside an embedded pane, like the other mounts of the list', async () => {
    vi.mocked(isEmbeddedPane).mockReturnValue(true)
    const spy = vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})] })
    const { container } = renderWithProviders(<SharedCrewsCards />)
    await act(async () => { await Promise.resolve() })
    expect(spy).not.toHaveBeenCalled()
    expect(container).toBeEmptyDOMElement()
  })

  it('reads a list with an offline Crew every 15 s only once a Crew was opened from here', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    withBridge()
    const spy = vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({
      crews: [crew({}), crew({ endpointId: 'ep-2', name: 'Off box', relayConnectionStatus: 'DISCONNECTED' })],
    })
    renderWithProviders(<SharedCrewsCards />)
    await screen.findAllByTestId('shared-crew-row')
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(spy).toHaveBeenCalledTimes(1)
    const u = userEvent.setup({ advanceTimers: vi.advanceTimersByTime })
    await u.click(screen.getByRole('button', { name: 'Open Platform team' }))
    await act(async () => { await vi.advanceTimersByTimeAsync(15_000) })
    expect(spy).toHaveBeenCalledTimes(2)
  })

  it('lists each Crew with its type and opens it through the bridge', async () => {
    const open = withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({
      crews: [
        crew({}),
        crew({ endpointId: 'ep-2', name: 'Quiet shift', crewType: 'PERSONAL', presence: 'GONE', relayConnectionStatus: 'DISCONNECTED' }),
      ],
    })
    renderWithProviders(<SharedCrewsCards />)
    const sharedRegion = await screen.findByRole('region', { name: 'Shared with me' })
    expect(screen.getByText('Shared Crews are managed by your admin in the AWS Management Console.')).toBeInTheDocument()
    const sharedRows = within(sharedRegion).getAllByTestId('shared-crew-row')
    expect(sharedRows).toHaveLength(1)
    expect(sharedRows[0]).toHaveTextContent('Platform team')
    expect(sharedRows[0]).toHaveTextContent('Shared')
    const personalRows = within(screen.getByRole('region', { name: 'My Crews' })).getAllByTestId('shared-crew-row')
    expect(personalRows).toHaveLength(1)
    expect(personalRows[0]).toHaveTextContent('Quiet shift')
    expect(personalRows[0]).toHaveTextContent('Private')
    expect(personalRows[0]).toHaveAttribute('aria-disabled', 'true')

    const u = userEvent.setup()
    await u.click(screen.getByRole('button', { name: 'Open Quiet shift' }))
    expect(open).not.toHaveBeenCalled()
    await u.click(screen.getByRole('button', { name: 'Open Platform team' }))
    expect(open).toHaveBeenCalledWith('ep-1')
  })

  it('says connecting, not offline, in the tooltip and description of a row whose host is connecting', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({
      crews: [
        // The host renews its lease, so it is up, but its tunnel is not yet.
        crew({ endpointId: 'ep-2', name: 'Build box', relayConnectionStatus: 'NOT_CONNECTED', lastSeenAt: null }),
        crew({ endpointId: 'ep-3', name: 'Data pipeline', presence: 'NOT_CONNECTED', relayConnectionStatus: 'NOT_CONNECTED' }),
      ],
    })
    renderWithProviders(<SharedCrewsCards />)
    await screen.findAllByTestId('shared-crew-row')
    const connecting = screen.getByRole('button', { name: 'Open Build box' })
    expect(connecting).toHaveAttribute('title', 'connecting · usually under a minute')
    expect(connecting).toHaveAccessibleDescription('connecting · usually under a minute')
    // The connecting status wraps, so a translated wait is never cut off; an offline one still truncates.
    const connectingLine = document.getElementById(connecting.getAttribute('aria-describedby') ?? '')
    expect(connectingLine).not.toHaveClass('truncate')
    expect(connectingLine).toHaveClass('break-words')
    const offline = screen.getByRole('button', { name: 'Open Data pipeline' })
    expect(offline).toHaveAttribute('title', 'This Crew is offline.')
    expect(offline).not.toHaveAttribute('aria-describedby')
    expect(within(offline).getByText('offline')).toHaveClass('truncate')
  })

  it('reads the clock once per row, so a row aging past the cutoff says one thing in its line, tooltip and description', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({
      crews: [crew({ endpointId: 'ep-2', name: 'Build box', relayConnectionStatus: 'NOT_CONNECTED', lastSeenAt: null })],
    })
    const { queryClient } = renderWithProviders(<SharedCrewsCards />)
    await screen.findAllByTestId('shared-crew-row')
    // Each read of the clock lands on the other side of the two-minute cutoff from the
    // one before, so a row that read it twice would say both connecting and offline.
    const renewed = Date.UTC(2026, 0, 1, 12)
    let reads = 0
    vi.spyOn(Date, 'now').mockImplementation(() => renewed + (reads++ % 2) * 3 * 60_000)
    // The query tells its readers on a later tick, so the update is flushed before reading.
    await act(async () => {
      queryClient.setQueryData<{ crews: RelayCrewEntry[] }>(RELAY_VIEWER_CREWS_KEY, old => ({
        ...old,
        // A new name, so finding the row by it shows the row drew again from this list.
        crews: [crew({ endpointId: 'ep-2', name: 'Build host', relayConnectionStatus: 'NOT_CONNECTED', lastSeenAt: renewed / 1000 })],
      }))
      await new Promise(resolve => setTimeout(resolve, 0))
    })
    const button = screen.getByRole('button', { name: 'Open Build host' })
    const line = document.getElementById('shared-crew-status-ep-2')
    vi.mocked(Date.now).mockRestore()
    const saysConnecting = !!line?.textContent?.includes('connecting')
    expect(button.getAttribute('title'))
      .toBe(saysConnecting ? 'connecting · usually under a minute' : 'This Crew is offline.')
    expect(button.getAttribute('aria-describedby')).toBe(saysConnecting ? 'shared-crew-status-ep-2' : null)
    expect(line?.classList.contains('break-words')).toBe(saysConnecting)
  })

  it('keeps the person\'s own Crews out of Shared with me', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({
      crews: [
        crew({ endpointId: 'ep-a', name: 'dev-desk', crewType: 'PERSONAL' }),
        crew({ endpointId: 'ep-b', name: 'home-box', crewType: 'personal' }),
      ],
    })
    renderWithProviders(<SharedCrewsCards />)
    const personal = await screen.findByRole('region', { name: 'My Crews' })
    expect(within(personal).getAllByTestId('shared-crew-row')).toHaveLength(2)
    const shared = screen.getByRole('region', { name: 'Shared with me' })
    expect(within(shared).queryByTestId('shared-crew-row')).toBeNull()
    expect(within(shared).getByTestId('shared-crews-empty')).toHaveTextContent("You don't have any Shared Crews to open yet.")
  })

  it('shows no My Crews section when every listed Crew is shared', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})] })
    renderWithProviders(<SharedCrewsCards />)
    expect(await screen.findByTestId('shared-crew-row')).toHaveTextContent('Platform team')
    expect(screen.queryByRole('region', { name: 'My Crews' })).toBeNull()
  })

  it('draws no Private rows when the page lists them in its own My Crews section', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({
      crews: [crew({ endpointId: 'ep-a', name: 'dev-desk', crewType: 'PERSONAL' })],
    })
    renderWithProviders(<SharedCrewsCards pageListsPersonalCrews />)
    const shared = await screen.findByRole('region', { name: 'Shared with me' })
    expect(within(shared).getByTestId('shared-crews-empty')).toHaveTextContent("You don't have any Shared Crews to open yet.")
    expect(screen.queryByRole('region', { name: 'My Crews' })).toBeNull()
    expect(screen.queryByTestId('shared-crew-row')).toBeNull()
  })

  it('records an opened Crew as seen and clears its New mark from the shared list', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({ unseen: true })] })
    const seen = vi.spyOn(api, 'relayViewerCrewsSeen').mockResolvedValue({ ok: true })
    const { queryClient } = renderWithProviders(<SharedCrewsCards />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Open Platform team' }))
    await waitFor(() => expect(seen).toHaveBeenCalledWith(['ep-1']))
    await waitFor(() => expect(
      queryClient.getQueryData<{ crews: RelayCrewEntry[] }>(RELAY_VIEWER_CREWS_KEY)?.crews[0].unseen).toBe(false))
  })

  it('shows a failed Open under its row', async () => {
    withBridge(vi.fn(async () => ({ ok: false, error: 'CREW_ACCESS_NOT_GRANTED' })))
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})] })
    renderWithProviders(<SharedCrewsCards />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Open Platform team' }))
    expect(await screen.findByTestId('shared-crew-refusal')).toHaveTextContent('You no longer have access to this Crew.')
    expect(screen.getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Go to Kiro account' })).toBeNull()
  })

  it('clears a row\'s refusal when the next Open succeeds', async () => {
    const open = withBridge(vi.fn(async (_id: string) => ({ ok: true }))
      .mockResolvedValueOnce({ ok: false, error: 'CREW_ACCESS_NOT_GRANTED' }))
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})] })
    vi.spyOn(api, 'relayViewerCrewsSeen').mockResolvedValue({ ok: true })
    renderWithProviders(<SharedCrewsCards />)
    const u = userEvent.setup()
    await u.click(await screen.findByRole('button', { name: 'Open Platform team' }))
    expect(await screen.findByTestId('shared-crew-refusal')).toBeInTheDocument()
    await u.click(screen.getByRole('button', { name: 'Open Platform team' }))
    await waitFor(() => expect(open).toHaveBeenCalledTimes(2))
    await waitFor(() => expect(screen.queryByTestId('shared-crew-refusal')).toBeNull())
  })

  it('shows an empty state and the setup card when no Crew is listed', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [] })
    renderWithProviders(<SharedCrewsCards />)
    expect(await screen.findByTestId('shared-crews-empty')).toHaveTextContent("You don't have any Shared Crews to open yet.")
    expect(screen.queryByTestId('shared-crew-row')).toBeNull()
    expect(screen.getByText('Set up a new Shared Crew')).toBeInTheDocument()
    const link = screen.getByRole('link', { name: 'Open the AWS Management Console' })
    expect(link).toHaveAttribute('href', 'https://console.aws.amazon.com/')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noreferrer')
  })

  it('says the relay domain setting hid the listed Crews instead of the empty state (row 65)', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [], offDomain: 1 })
    renderWithProviders(<SharedCrewsCards />)
    expect(await screen.findByTestId('shared-crews-off-domain')).toHaveTextContent('tunnel.relay_viewer_relay_domain')
    expect(screen.queryByTestId('shared-crews-empty')).toBeNull()
  })

  it.each([[409, 'SIGNED_OUT'], [403, 'REMOTE_ACCESS_DISABLED']])(
    'renders nothing, with no notice, when the read answers %i %s',
    async (status, code) => {
      withBridge()
      vi.spyOn(api, 'relayViewerCrews').mockRejectedValue(new ApiError(status, 'refused', JSON.stringify({ code })))
      const { container, queryClient } = renderWithProviders(<SharedCrewsCards />)
      await waitFor(() => expect(queryClient.getQueryState(RELAY_VIEWER_CREWS_KEY)?.status).toBe('error'))
      expect(container).toBeEmptyDOMElement()
    },
  )

  it('says the list could not be read when the first read fails', async () => {
    withBridge()
    vi.spyOn(api, 'relayViewerCrews').mockRejectedValue(new ApiError(502, 'Bad Gateway', JSON.stringify({ code: 'SERVICE_ERROR' })))
    renderWithProviders(<SharedCrewsCards />)
    expect(await screen.findByTestId('shared-crews-refresh-failed')).toHaveTextContent("Couldn't load your Shared Crews.")
    expect(screen.getByRole('button', { name: /Ask the agent/ })).toBeInTheDocument()
    expect(screen.queryByTestId('shared-crews-empty')).toBeNull()
  })

  it('keeps the rows through a later failed read and says the read failed', async () => {
    withBridge()
    const spy = vi.spyOn(api, 'relayViewerCrews').mockResolvedValueOnce({ crews: [crew({})] })
    const { queryClient } = renderWithProviders(<SharedCrewsCards />)
    expect(await screen.findByTestId('shared-crew-row')).toHaveTextContent('Platform team')
    expect(screen.queryByTestId('shared-crews-refresh-failed')).toBeNull()
    spy.mockRejectedValueOnce(new ApiError(502, 'Bad Gateway', JSON.stringify({ code: 'SERVICE_ERROR' })))
    await act(async () => { await queryClient.refetchQueries({ queryKey: RELAY_VIEWER_CREWS_KEY }) })
    expect(await screen.findByTestId('shared-crews-refresh-failed')).toHaveTextContent("Couldn't refresh your Shared Crews. This is the last list loaded.")
    expect(screen.getByTestId('shared-crew-row')).toHaveTextContent('Platform team')
  })

  it('links a signed-out Open refusal under its row, and no other refusal', async () => {
    withBridge(vi.fn(async () => ({ ok: false, error: 'SIGNED_OUT' })))
    vi.spyOn(api, 'relayViewerCrews').mockResolvedValue({ crews: [crew({})] })
    renderWithProviders(<SharedCrewsCards />)
    await userEvent.setup().click(await screen.findByRole('button', { name: 'Open Platform team' }))
    expect(await screen.findByTestId('shared-crew-refusal')).toHaveTextContent('Sign in to Kiro to open this Crew.')
    expect(screen.getByRole('link', { name: 'Go to Kiro account' })).toHaveAttribute('href', KIRO_SIGN_IN_PATH)
    // Signed out is a state, not a failure (Bug Bash row 62): a status, no alert, no hand-off.
    expect(screen.getByTestId('shared-crew-refusal')).toHaveAttribute('role', 'status')
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByRole('button', { name: /Ask the agent/ })).toBeNull()
  })
})
