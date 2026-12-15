/**
 * The pane relay consumer (RFC rfc-remote-crew-pane-relay): on a NON-loopback
 * origin with the relay on, a remote crew's pane loads from the hub's own origin
 * under `/instance-pane/<capability>/` instead of the loopback forward port. On a
 * loopback origin, or with the relay off, nothing changes.
 *
 * Not the peer relay-client "Relay Crew Panes" -- a different subsystem.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import InstancesViewport from '../components/InstancesViewport'
import { RELAY_PANE_SANDBOX } from '../utils/instancePaneRelayUrl'
import { i18nT } from '../i18n/t'

vi.mock('../lib/electron', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/electron')>()),
  isElectron: () => true,
}))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) { super(message); this.status = status }
  },
  api: {
    listInstances: vi.fn(),
    connectInstance: vi.fn().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' }),
    disconnectInstance: vi.fn().mockResolvedValue({}),
    refreshInstanceToken: vi.fn().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' }),
    mintPaneRelayCapability: vi.fn(),
  },
}))
import { api } from '../api/client'

// Each wait crosses the instance list query, the mint and the render; give the
// chain an explicit budget rather than the default 1 s.
const MINT_WAIT = { timeout: 5000 }

const TUNNEL_HOST = 'dash.example'

function setHostname(hostname: string, protocol = 'https:') {
  // jsdom's window.location is read-only; redefine it for the test.
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...window.location, hostname, protocol, host: hostname, origin: `${protocol}//${hostname}` },
  })
}

const LIST_WITH_RELAY = (paneRelay: boolean) => ({
  instances: [
    {
      id: 'cd-1', name: 'Cloud One', ssh_host: 'cd-1-alias', remote_port: 7777, local_port: 7778,
      ttl: '20h', remote_bin: '',
      status: { instance_id: 'cd-1', state: 'connected', local_port: 7778, remote_port: 7777 },
    },
  ],
  warm_set_cap: 5,
  pane_relay: paneRelay,
})

function storeWithWarmCd1() {
  return createTestStore({
    instances: { warm: { 'cd-1': { port: 7778, token: 'tok' } }, activeId: 'cd-1', mru: ['cd-1'], unread: {}, ready: {} },
  })
}

const origLocation = window.location

/** What the front answers the viewport's one probe of `/api/health`; every other request goes on as before. */
function frontAnswers(answer: () => Promise<Response>) {
  const realFetch = globalThis.fetch
  const probe = vi.fn((_input: RequestInfo | URL, _init?: RequestInit) => answer())
  vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => (
    input === '/api/health' ? probe(input, init) : realFetch(input, init)
  ))
  return probe
}

/** Mount a relayed pane that never announces readiness and let its watchdog fire. */
async function timedOutRelayPane() {
  setHostname(TUNNEL_HOST)
  vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
  // Fake timers from the start, so the watchdog armed when the frame mounts is
  // one this test can advance; shouldAdvanceTime lets the query and mint settle.
  vi.useFakeTimers({ shouldAdvanceTime: true })
  const view = renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
  await waitFor(() => expect(document.querySelector('iframe[src^="/instance-pane/"]')).not.toBeNull(), MINT_WAIT)
  await waitFor(() => expect(view.queryClient.getQueryState(['pane-relay-front'])?.status).toBe('success'), MINT_WAIT)
  await act(async () => { vi.advanceTimersByTime(15_000) })
  return screen.getByTestId('instances-viewport-timeout-error')
}

beforeEach(() => {
  vi.clearAllMocks()
  // The front is unreachable unless a test says otherwise: the verdict is unknown.
  frontAnswers(() => Promise.reject(new TypeError('Failed to fetch')))
  // A reset, not a clear: a one-shot answer a test left queued must not reach the next.
  vi.mocked(api.mintPaneRelayCapability).mockReset()
  vi.mocked(api.mintPaneRelayCapability).mockResolvedValue({
    capability: 'cap-test', expires_in_secs: 900, hard_expires_in_secs: 3600,
  })
})

afterEach(() => {
  Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  vi.unstubAllGlobals()
})

describe('InstancesViewport pane relay consumer', () => {
  it('surfaces the error panel with Retry when a relayed pane never becomes ready', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    // Fake timers from the start, so the watchdog armed when the frame mounts is
    // one this test can advance; shouldAdvanceTime lets the query and mint settle.
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
      // The relay frame mounts once its capability lands; its document (a relay
      // error page here) never announces readiness.
      await waitFor(() => expect(document.querySelector('iframe[src^="/instance-pane/"]')).not.toBeNull(), MINT_WAIT)
      await act(async () => { vi.advanceTimersByTime(15_000) })
      expect(screen.getByText(/Pane failed to load/i)).toBeInTheDocument()
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([
    ['the gateway\'s health JSON', () => Promise.resolve(new Response(JSON.stringify({ ok: true }), { status: 200 }))],
    ['a 2xx that is not the health JSON', () => Promise.resolve(new Response('<html>Sign in</html>', { status: 200 }))],
    ['a network error', () => Promise.reject(new TypeError('Failed to fetch'))],
  ])('keeps the timeout text and adds the sign-in line when the front answers the probe with %s', async (_what, answer) => {
    const fetchMock = frontAnswers(answer)
    try {
      const notice = await timedOutRelayPane()
      // Today's text, then the one conditional line. It never claims the pane's page loaded.
      const text = i18nT('components.instancesViewport.relay_pane_never_loaded')
      expect(text.startsWith(i18nT('components.instancesViewport.the_tunnel_looks_connected_but_the_remote_dashbo'))).toBe(true)
      expect(notice).toHaveTextContent(text)
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
      expect(fetchMock).toHaveBeenCalledTimes(1)
      expect(fetchMock).toHaveBeenCalledWith('/api/health', { credentials: 'omit', cache: 'no-store', redirect: 'manual' })
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([
    ['a 401', () => Promise.resolve(new Response('', { status: 401 }))],
    ['a 403', () => Promise.resolve(new Response('', { status: 403 }))],
    ['a redirect to its sign-in page', () => Promise.resolve({ type: 'opaqueredirect', status: 0, ok: false } as Response)],
  ])('says the relay cannot work here when the front answers the probe with %s', async (_what, answer) => {
    frontAnswers(answer)
    try {
      const notice = await timedOutRelayPane()
      // The non-loopback card's own text, not the generic "it may be restarting".
      expect(notice).toHaveTextContent(i18nT('components.instancesViewport.relay_front_signs_in'))
      expect(notice).not.toHaveTextContent(i18nT('components.instancesViewport.the_tunnel_looks_connected_but_the_remote_dashbo'))
      expect(screen.getByRole('button', { name: /Retry/i })).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it('offers no enable steps behind a front that signs in every request, with the relay off', async () => {
    frontAnswers(() => Promise.resolve(new Response('', { status: 403 })))
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(false))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    await waitFor(() => expect(screen.getByText(i18nT('components.instancesViewport.relay_front_signs_in'))).toBeInTheDocument(), MINT_WAIT)
    expect(screen.queryByText('kirocrew config set instances.pane_relay true')).toBeNull()
    expect(document.querySelector('iframe')).toBeNull()
  })

  it('does not probe the front on a loopback origin', async () => {
    const fetchMock = frontAnswers(() => Promise.resolve(new Response('', { status: 403 })))
    setHostname('localhost', 'http:')
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull(), MINT_WAIT)
    expect(fetchMock).not.toHaveBeenCalled()
  })

  it('loads the pane through the relay path on a non-loopback origin with the relay on', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })

    // The mint is called for the warm crew, and the iframe loads the relay URL.
    await waitFor(() => expect(api.mintPaneRelayCapability).toHaveBeenCalledWith('cd-1', undefined), MINT_WAIT)
    const frame = await waitFor(() => {
      const el = document.querySelector('iframe') as HTMLIFrameElement | null
      expect(el).not.toBeNull()
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    const src = frame.getAttribute('src') || ''
    expect(src.startsWith('/instance-pane/cap-test/')).toBe(true)
    // The frame itself is opaque: never allow-same-origin on the hub origin.
    expect(frame.getAttribute('sandbox')).toBe(RELAY_PANE_SANDBOX)
    // No loopback URL and no token: the hub holds the remote session.
    expect(src).not.toContain('http://')
    expect(src).not.toContain('token=')
  })

  it('repairs an auth denial from a relayed pane with a token refresh, never a reload', async () => {
    // The relay reaches the remote with the manager-held token, so the pane's
    // mc-auth-expired means that token went stale. It takes the bounded re-mint
    // path; the pane keeps its capability and its URL (no reload, no new mint).
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const frame = await waitFor(() => {
      const el = document.querySelector('iframe') as HTMLIFrameElement | null
      expect(el?.getAttribute('src') || '').toContain('/instance-pane/cap-test/')
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    const src = frame.getAttribute('src')
    // The relay pane is attributed by its sending window (its origin is "null").
    const paneWindow = { postMessage: vi.fn() }
    Object.defineProperty(frame, 'contentWindow', { value: paneWindow, configurable: true })
    await act(async () => {
      const ev = new MessageEvent('message', { data: { type: 'mc-auth-expired' }, origin: 'null' })
      Object.defineProperty(ev, 'source', { value: paneWindow })
      window.dispatchEvent(ev)
    })
    await waitFor(() => expect(api.refreshInstanceToken).toHaveBeenCalledTimes(1), MINT_WAIT)
    expect(api.mintPaneRelayCapability).toHaveBeenCalledTimes(1)
    expect((document.querySelector('iframe') as HTMLIFrameElement).getAttribute('src')).toBe(src)
  })

  it('shows a refused mint with its reason instead of the localhost-only card', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    vi.mocked(api.mintPaneRelayCapability).mockRejectedValue(new Error('the remote crew runs another version'))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const notice = await waitFor(() => {
      const el = document.querySelector('[data-testid="instances-viewport-relay-mint-error"]')
      expect(el).not.toBeNull()
      return el as HTMLElement
    }, MINT_WAIT)
    expect(notice.textContent).toContain('the remote crew runs another version')
  })

  it('says the remote-version refusal in the reader\'s language, with what to do next', async () => {
    const { ApiError } = await import('../api/apiError')
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    vi.mocked(api.mintPaneRelayCapability).mockRejectedValueOnce(new ApiError(
      409,
      'the remote crew runs another version; update it to use the relay',
      JSON.stringify({ error: 'the remote crew runs another version; update it to use the relay', code: 'pane_relay_remote_unsupported' }),
    ))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const notice = await waitFor(() => {
      const el = document.querySelector('[data-testid="instances-viewport-relay-mint-error"]')
      expect(el).not.toBeNull()
      return el as HTMLElement
    }, MINT_WAIT)
    expect(notice.textContent).toContain(i18nT('components.instancesViewport.relay_pane_remote_version'))
    expect(notice.textContent).not.toContain('update it to use the relay')
  })

  it('mints a new capability when Retry starts a relayed pane over', async () => {
    // A capability is bound to the forward it was minted for; Retry may rebuild
    // that forward, so the pane must come back on a fresh capability, never the
    // old one the relay would answer 404 for.
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    vi.mocked(api.mintPaneRelayCapability)
      .mockResolvedValueOnce({ capability: 'cap-test', expires_in_secs: 900, hard_expires_in_secs: 3600 })
      .mockResolvedValueOnce({ capability: 'cap-new', expires_in_secs: 900, hard_expires_in_secs: 3600 })
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
      await waitFor(() => expect(document.querySelector('iframe[src^="/instance-pane/cap-test/"]')).not.toBeNull(), MINT_WAIT)
      await act(async () => { vi.advanceTimersByTime(15_000) })
      await act(async () => { screen.getByRole('button', { name: /Retry/i }).click() })
      await waitFor(() => expect(api.connectInstance).toHaveBeenCalled(), MINT_WAIT)
      await waitFor(() => expect(document.querySelector('iframe[src^="/instance-pane/cap-new/"]')).not.toBeNull(), MINT_WAIT)
      expect(api.mintPaneRelayCapability).toHaveBeenCalledTimes(2)
    } finally {
      vi.useRealTimers()
    }
  })

  it('leaves the remote tab when a refused mint is handed to the agent', async () => {
    // The card covers the local chat the hand-off opens, so asking the agent
    // must return to Local or the chat stays hidden behind it.
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    vi.mocked(api.mintPaneRelayCapability).mockRejectedValue(new Error('the remote crew runs another version'))
    const store = storeWithWarmCd1()
    renderWithProviders(<InstancesViewport />, { store })
    const ask = await waitFor(() => screen.getByText(i18nT('components.askAgent.ask_the_agent')), MINT_WAIT)
    await act(async () => { ask.click() })
    await waitFor(() => expect(store.getState().instances.activeId).toBeNull(), MINT_WAIT)
  })

  it('keeps the loopback pane byte-identical on a loopback origin', async () => {
    setHostname('localhost', 'http:')
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })

    const frame = await waitFor(() => {
      const el = document.querySelector('iframe') as HTMLIFrameElement | null
      expect(el).not.toBeNull()
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    expect(frame.getAttribute('src')).toBe('http://localhost:7778/?token=tok')
    expect(frame.hasAttribute('sandbox')).toBe(false)
    // On loopback the relay is never used, so no capability is minted.
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
  })

  it('does not mint or mount when the relay is off on a non-loopback origin', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(false))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })

    // Let the query resolve and effects settle inside act, so a late state update
    // does not trip the act-warning gate. The relay is off, so no mint, no iframe.
    await waitFor(() => expect(api.listInstances).toHaveBeenCalled(), MINT_WAIT)
    await act(async () => { await Promise.resolve() })
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
    expect(document.querySelector('iframe')).toBeNull()
  })
})
