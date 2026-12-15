/**
 * The remote-crew viewport's two pane cards: the non-loopback card names the
 * crew and says why the pane cannot load, and the reconnect bar leaves the pane
 * in place and starts it over only when the person presses Reconnect.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { fireEvent, screen, waitFor } from '@testing-library/react'

import { renderWithProviders } from './helpers'
import { NonLoopbackCard, RelayMintErrorCard, RelayReconnectBar } from '../components/PaneRelayCards'
import { i18nT } from '../i18n/t'

const COMMAND = 'kirocrew config set instances.pane_relay true'
const SIGNS_IN = 'components.instancesViewport.relay_front_signs_in'

/** What the front answers the card's one probe of `/api/health`; every other request goes on as before. */
function frontAnswers(answer: () => Promise<Response>) {
  const realFetch = globalThis.fetch
  const probe = vi.fn((_input: RequestInfo | URL, _init?: RequestInit) => answer())
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => (
    input === '/api/health' ? probe(input, init) : realFetch(input, init)
  ))
  return probe
}

/** Render the non-loopback card and wait for its probe of the front to settle. */
async function renderNonLoopbackCard() {
  const view = renderWithProviders(<NonLoopbackCard name="devbox" dragStrip={null} />)
  await waitFor(() => expect(view.queryClient.getQueryState(['pane-relay-front'])?.status).toBe('success'))
  return view
}

describe('PaneRelayCards', () => {
  // The front is unreachable unless a test says otherwise: the verdict is unknown.
  beforeEach(() => { frontAnswers(() => Promise.reject(new TypeError('Failed to fetch'))) })
  afterEach(() => { vi.unstubAllGlobals() })

  it('names the crew and why its pane needs a local address', async () => {
    await renderNonLoopbackCard()
    expect(screen.getByText('devbox')).toBeInTheDocument()
    expect(screen.getByText(i18nT('components.instancesViewport.pane_needs_loopback_origin'))).toBeInTheDocument()
    // The card shows the command that turns the relay on, ready to copy.
    expect(screen.getByText('kirocrew config set instances.pane_relay true')).toBeInTheDocument()
  })

  it('says what the command turns on, then numbers the steps on the gateway machine', async () => {
    await renderNonLoopbackCard()
    expect(screen.getByText(i18nT('components.instancesViewport.pane_relay_enable_what'))).toBeInTheDocument()
    const steps = screen.getAllByRole('listitem')
    expect(steps).toHaveLength(2)
    // Step 1 names the gateway computer and carries the command; step 2 reloads.
    expect(steps[0]).toHaveTextContent(i18nT('components.instancesViewport.pane_relay_enable_step_run'))
    expect(steps[0]).toHaveTextContent('kirocrew config set instances.pane_relay true')
    expect(steps[1]).toHaveTextContent(i18nT('components.instancesViewport.pane_relay_enable_step_reload'))
  })

  it('probes the front once, with no credentials and without following a redirect', async () => {
    const fetchMock = frontAnswers(() => Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 })))
    await renderNonLoopbackCard()
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock).toHaveBeenCalledWith('/api/health', { credentials: 'omit', cache: 'no-store', redirect: 'manual' })
  })

  it.each([
    ['the gateway\'s health JSON', () => Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }))],
    ['a 2xx that is not the health JSON', () => Promise.resolve(new Response('<html>Sign in</html>', { status: 200 }))],
    ['a network error', () => Promise.reject(new TypeError('Failed to fetch'))],
    ['another status', () => Promise.resolve(new Response('bad gateway', { status: 502 }))],
  ])('keeps the enable steps when the front answers the probe with %s', async (_what, answer) => {
    frontAnswers(answer)
    await renderNonLoopbackCard()
    expect(screen.getByText(i18nT('components.instancesViewport.pane_needs_loopback_origin'))).toBeInTheDocument()
    expect(screen.getByText(COMMAND)).toBeInTheDocument()
    expect(screen.getAllByRole('listitem')).toHaveLength(2)
    expect(screen.queryByText(i18nT(SIGNS_IN))).toBeNull()
  })

  it.each([
    ['a 401', () => Promise.resolve(new Response('', { status: 401 }))],
    ['a 403', () => Promise.resolve(new Response('', { status: 403 }))],
    ['a redirect to its sign-in page', () => Promise.resolve({ type: 'opaqueredirect', status: 0, ok: false } as Response)],
  ])('says the relay cannot work here, with the localhost route, when the front answers the probe with %s', async (_what, answer) => {
    frontAnswers(answer)
    await renderNonLoopbackCard()
    expect(screen.getByText('devbox')).toBeInTheDocument()
    const text = screen.getByText(i18nT(SIGNS_IN))
    expect(text).toHaveTextContent('http://localhost:<port>')
    // The steps that turn the relay on are gone: behind this front they are a dead end.
    expect(screen.queryByText(i18nT('components.instancesViewport.pane_needs_loopback_origin'))).toBeNull()
    expect(screen.queryByText(COMMAND)).toBeNull()
    expect(screen.queryAllByRole('listitem')).toHaveLength(0)
  })

  it('shows a refused mint with its reason and a Retry', () => {
    const onRetry = vi.fn()
    renderWithProviders(
      <RelayMintErrorCard name="devbox" error="the remote crew runs another version" onRetry={onRetry} onHandoff={() => {}} dragStrip={null} />,
    )
    expect(screen.getByText(i18nT('components.instancesViewport.relay_pane_unavailable'))).toBeInTheDocument()
    expect(screen.getByTestId('instances-viewport-relay-mint-error')).toHaveTextContent('the remote crew runs another version')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_retry') }))
    expect(onRetry).toHaveBeenCalledTimes(1)
    expect(screen.getByText(i18nT('components.askAgent.ask_the_agent'))).toBeInTheDocument()
  })

  it('reconnects only on the button', () => {
    const onReconnect = vi.fn()
    renderWithProviders(<RelayReconnectBar onReconnect={onReconnect} />)
    expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.instancesViewport.relay_pane_expired'))
    // A card at the top, never a bar over the pane's composer and rail at the bottom.
    expect(screen.getByRole('status').className).not.toMatch(/\bbottom-0\b|\bleft-0\b/)
    expect(onReconnect).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_reconnect') }))
    expect(onReconnect).toHaveBeenCalledTimes(1)
  })

  it('folds the reconnect card to its title and Reconnect, and opens it again', () => {
    const onReconnect = vi.fn()
    renderWithProviders(<RelayReconnectBar onReconnect={onReconnect} />)
    const hide = screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_expired_hide') })
    expect(hide).toHaveAttribute('aria-expanded', 'true')
    fireEvent.click(hide)
    // Still one card: its title and Reconnect stay, the explanation is only hidden.
    expect(screen.getByRole('status')).toHaveTextContent(i18nT('components.instancesViewport.relay_pane_expired'))
    expect(screen.getByText(i18nT('components.instancesViewport.relay_pane_expired_how')).closest('[aria-hidden]'))
      .toHaveAttribute('aria-hidden', 'true')
    const show = screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_expired_show') })
    expect(show).toHaveAttribute('aria-expanded', 'false')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.instancesViewport.relay_pane_reconnect') }))
    expect(onReconnect).toHaveBeenCalledTimes(1)
    fireEvent.click(show)
    expect(screen.getByText(i18nT('components.instancesViewport.relay_pane_expired_how')).closest('[aria-hidden]'))
      .toHaveAttribute('aria-hidden', 'false')
  })
})
