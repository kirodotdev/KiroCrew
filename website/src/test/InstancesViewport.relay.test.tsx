/**
 * The pane relay consumer (RFC rfc-remote-crew-pane-relay): on a NON-loopback
 * origin with the relay on, a remote crew's pane loads from the hub's own origin
 * under `/instance-pane/<capability>/` instead of the loopback forward port. On a
 * loopback origin, or with the relay off, nothing changes.
 *
 * Not the peer relay-client "Relay Crew Panes" -- a different subsystem.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, fireEvent, screen, waitFor } from '@testing-library/react'

import { renderWithProviders, createTestStore } from './helpers'
import InstancesViewport from '../components/InstancesViewport'
import { RELAY_PANE_SANDBOX } from '../utils/instancePaneRelayUrl'
import { i18nT } from '../i18n/t'

vi.mock('../lib/electron', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/electron')>()),
  isElectron: () => true,
}))
vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))

const safeReload = vi.hoisted(() => ({ on: false }))
vi.mock('../lib/safeReload', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../lib/safeReload')>()),
  isSafeReload: () => safeReload.on,
}))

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

function setHostname(hostname: string, protocol = 'https:', port = '') {
  // jsdom's window.location is read-only; redefine it for the test.
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...window.location, hostname, protocol, port, host: hostname, origin: `${protocol}//${hostname}` },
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

// The sign-in-front probe's one request. Every other fetch goes to the real one.
function answerHealth(answer: () => Response) {
  const real = globalThis.fetch
  return vi.spyOn(globalThis, 'fetch').mockImplementation((input, init) =>
    String(input) === '/api/health' ? Promise.resolve(answer()) : real(input, init))
}

const origLocation = window.location

beforeEach(() => {
  vi.clearAllMocks()
  safeReload.on = false
  // A reset, not a clear: a one-shot answer a test left queued must not reach the next.
  vi.mocked(api.mintPaneRelayCapability).mockReset()
  vi.mocked(api.mintPaneRelayCapability).mockResolvedValue({
    capability: 'cap-test', expires_in_secs: 900, hard_expires_in_secs: 3600,
  })
})

afterEach(() => {
  Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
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

  it('a ready relayed pane that stops answering the lease ping shows the panel', async () => {
    // The relay pane is opaque: the ping goes out to `*`, and only a reply from
    // its own window with origin "null" and the current nonce renews the lease.
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    const store = storeWithWarmCd1()
    renderWithProviders(<InstancesViewport />, { store })
    const frame = await waitFor(() => {
      const el = document.querySelector('iframe[src^="/instance-pane/"]') as HTMLIFrameElement | null
      expect(el).not.toBeNull()
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    const paneWindow = { postMessage: vi.fn() }
    Object.defineProperty(frame, 'contentWindow', { value: paneWindow, configurable: true })
    const fromPane = (data: unknown) => act(async () => {
      const ev = new MessageEvent('message', { data, origin: 'null' })
      Object.defineProperty(ev, 'source', { value: paneWindow })
      window.dispatchEvent(ev)
    })
    const lastPing = () => paneWindow.postMessage.mock.calls.filter(c => c[0]?.type === 'mc-embedded-ping').at(-1)
    vi.useFakeTimers()
    try {
      await fromPane({ type: 'mc-embedded-ready', v: 1, lease: 1 })
      expect(store.getState().instances.ready['cd-1']).toBe(true)
      await act(async () => { fireEvent.load(frame) })
      expect(lastPing()?.[1]).toBe('*')
      await fromPane({ type: 'mc-embedded-alive', v: 1, nonce: lastPing()?.[0].nonce })
      await act(async () => { vi.advanceTimersByTime(15_000) })
      expect(store.getState().instances.ready['cd-1']).toBe(true)

      // The relayed document goes away: the next load is never answered.
      await act(async () => { fireEvent.load(frame) })
      await act(async () => { vi.advanceTimersByTime(15_000) })
      expect(store.getState().instances.ready['cd-1']).toBeUndefined()
      // A lost lease only clears ready: no remount, no token re-mint.
      expect(document.querySelector('iframe[src^="/instance-pane/"]')).toBe(frame)
      expect(api.refreshInstanceToken).not.toHaveBeenCalled()
      await act(async () => { vi.advanceTimersByTime(15_000) })
      expect(screen.getByText(/Pane failed to load/i)).toBeInTheDocument()
    } finally {
      vi.useRealTimers()
    }
  })

  it.each([
    ['signs in every request', () => new Response('Access Required', { status: 403 }), true],
    ['lets the probe through', () => new Response(JSON.stringify({ ok: true }), { status: 200 }), false],
  ])('when the front %s, the watchdog says so or keeps a conditional hint', async (_label, answer, signin) => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    const health = answerHealth(answer)
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
      await waitFor(() => expect(document.querySelector('iframe[src^="/instance-pane/"]')).not.toBeNull(), MINT_WAIT)
      await waitFor(() => expect(health).toHaveBeenCalledWith('/api/health', expect.objectContaining({ credentials: 'omit' })), MINT_WAIT)
      await act(async () => { vi.advanceTimersByTime(15_000) })
      const notice = screen.getByTestId('instances-viewport-timeout-error')
      const generic = i18nT('components.instancesViewport.the_tunnel_looks_connected_but_the_remote_dashbo')
      if (signin) {
        expect(notice).toHaveTextContent(i18nT('components.instancesViewport.pane_relay_signin_front_how'))
        expect(notice).not.toHaveTextContent(generic)
      } else {
        // The hub cannot tell a refused pane from a restarting remote: both stay.
        expect(notice).toHaveTextContent(generic)
        expect(notice).toHaveTextContent(i18nT('components.instancesViewport.relay_pane_signin_hint'))
      }
    } finally {
      vi.useRealTimers()
    }
  })

  it('names the localhost route instead of the relay steps behind a front that signs in every request', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(false))
    answerHealth(() => new Response(null, { status: 401 }))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    expect(await screen.findByText(i18nT('components.instancesViewport.pane_relay_signin_front_how'), {}, MINT_WAIT)).toBeInTheDocument()
    expect(screen.queryByText('kirocrew config set instances.pane_relay true')).toBeNull()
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

  it('loads a relayed pane safe when this page is a safe reload', async () => {
    safeReload.on = true
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const src = await waitFor(() => {
      const value = document.querySelector('iframe')?.getAttribute('src') || ''
      expect(value.startsWith('/instance-pane/cap-test/')).toBe(true)
      return value
    }, MINT_WAIT)
    expect(new URLSearchParams(src.split('?')[1] ?? '').get('safe')).toBe('1')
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

  it('hands a relayed pane a MessagePort when it says hello, and reads the pane over it', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const frame = await waitFor(() => {
      const el = document.querySelector('iframe') as HTMLIFrameElement | null
      expect(el?.getAttribute('src') || '').toContain('/instance-pane/cap-test/')
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    const paneWindow = { postMessage: vi.fn() }
    Object.defineProperty(frame, 'contentWindow', { value: paneWindow, configurable: true })
    const hello = (source: unknown) => {
      const ev = new MessageEvent('message', { data: { type: 'mc-pane-port-hello', v: 1 }, origin: 'null' })
      Object.defineProperty(ev, 'source', { value: source })
      window.dispatchEvent(ev)
    }

    // A window the parent did not mount for a pane gets no port.
    const stranger = { postMessage: vi.fn() }
    await act(async () => hello(stranger))
    expect(stranger.postMessage).not.toHaveBeenCalled()

    await act(async () => hello(paneWindow))
    expect(paneWindow.postMessage).toHaveBeenCalledTimes(1)
    const [grant, target, transfer] = paneWindow.postMessage.mock.calls[0]
    expect(grant).toEqual({ type: 'mc-pane-port', v: 1 })
    expect(target).toBe('*')

    // What the pane says over its port is read as that pane's own message.
    ;(transfer[0] as MessagePort).postMessage({ type: 'mc-auth-expired' })
    await waitFor(() => expect(api.refreshInstanceToken).toHaveBeenCalledTimes(1), MINT_WAIT)
  })

  it('hands a direct pane its port at that pane\'s own origin, never at *', async () => {
    setHostname('localhost', 'http:')
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const frame = await waitFor(() => {
      const el = document.querySelector('iframe') as HTMLIFrameElement | null
      expect(el?.getAttribute('src')).toBe('http://localhost:7778/?token=tok')
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    const paneWindow = { postMessage: vi.fn() }
    Object.defineProperty(frame, 'contentWindow', { value: paneWindow, configurable: true })
    await act(async () => {
      const ev = new MessageEvent('message', { data: { type: 'mc-pane-port-hello', v: 1 }, origin: 'http://localhost:7778' })
      Object.defineProperty(ev, 'source', { value: paneWindow })
      window.dispatchEvent(ev)
    })
    const grants = paneWindow.postMessage.mock.calls.filter(c => c[0]?.type === 'mc-pane-port')
    expect(grants).toHaveLength(1)
    expect(grants[0][1]).toBe('http://localhost:7778')
  })

  it('sends a reloaded pane its model by postMessage, not into the dead port, and grants a fresh port', async () => {
    setHostname(TUNNEL_HOST)
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    const frame = await waitFor(() => {
      const el = document.querySelector('iframe') as HTMLIFrameElement | null
      expect(el?.getAttribute('src') || '').toContain('/instance-pane/cap-test/')
      return el as HTMLIFrameElement
    }, MINT_WAIT)
    const paneWindow = { postMessage: vi.fn() }
    Object.defineProperty(frame, 'contentWindow', { value: paneWindow, configurable: true })
    const say = (data: unknown) => {
      const ev = new MessageEvent('message', { data, origin: 'null' })
      Object.defineProperty(ev, 'source', { value: paneWindow })
      window.dispatchEvent(ev)
    }
    await act(async () => say({ type: 'mc-pane-port-hello', v: 1 }))
    expect(paneWindow.postMessage).toHaveBeenCalledTimes(1)
    paneWindow.postMessage.mockClear()

    // The document reloaded: it announces itself again. Its port died with the old one.
    await act(async () => say({ type: 'mc-embedded-ready', v: 1 }))
    const sent = paneWindow.postMessage.mock.calls.map(c => c[0]?.type)
    expect(sent).toContain('mc-host-model')
    expect(sent).toContain('mc-embedded-ack')

    await act(async () => say({ type: 'mc-pane-port-hello', v: 1 }))
    expect(paneWindow.postMessage.mock.calls.filter(c => c[0]?.type === 'mc-pane-port')).toHaveLength(1)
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
    const health = answerHealth(() => new Response(null, { status: 403 }))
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
    // Nor is the front probed: the relay is never offered here.
    expect(health).not.toHaveBeenCalledWith('/api/health', expect.anything())
  })

  it.each([
    ['a pod on its own link host', 'kc-pod-7462.localhost', '/instance-pane/cap-test/'],
    ['a pod on its tagged link host', 'kc-pod-7462-3f9a01bc77de.localhost', '/instance-pane/cap-test/'],
    ['the link host of another port', 'kc-pod-7463.localhost', 'http://kc-pod-7463.localhost:7778/?token=tok'],
    ['another *.localhost name', 'kirocrew.localhost', 'http://kirocrew.localhost:7778/?token=tok'],
  ])('on %s the pane loads from the right place', async (_label, hostname, src) => {
    setHostname(hostname, 'http:', '7462')
    vi.mocked(api.listInstances).mockResolvedValue(LIST_WITH_RELAY(true))
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    await waitFor(() => expect(document.querySelector('iframe')?.getAttribute('src')).toBe(src), MINT_WAIT)
  })

  it('on a pod link host with the relay on, a crew that is not connected keeps its error panel and Retry', async () => {
    setHostname('kc-pod-7462.localhost', 'http:', '7462')
    const list = LIST_WITH_RELAY(true)
    list.instances[0].status.state = 'error'
    vi.mocked(api.listInstances).mockResolvedValue({ ...list, pod: 'demo' })
    const store = createTestStore({
      instances: { warm: {}, activeId: 'cd-1', mru: ['cd-1'], unread: {}, ready: {} },
    })
    renderWithProviders(<InstancesViewport />, { store })
    expect(await screen.findByRole('button', { name: /Retry/i }, MINT_WAIT)).toBeInTheDocument()
    expect(screen.queryByText(/config set instances\.pane_relay/)).toBeNull()
  })

  it('on a pod link host, a crew list that fails ends in the error panel with Retry, never in the setup command', async () => {
    setHostname('kc-pod-7462.localhost', 'http:', '7462')
    vi.mocked(api.listInstances).mockRejectedValue(new Error('offline'))
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
      await act(async () => { vi.advanceTimersByTime(15_000) })
      expect(screen.getByText(/Pane failed to load/i)).toBeInTheDocument()
      expect(screen.getByTestId('instances-viewport-panel-error')).toHaveTextContent('offline')
      expect(screen.queryByText(/config set instances\.pane_relay/)).toBeNull()

      // Retry reads the list again, not the crew, and the pane then loads.
      vi.mocked(api.listInstances).mockResolvedValue({ ...LIST_WITH_RELAY(true), pod: 'demo' })
      await act(async () => { screen.getByRole('button', { name: /Retry/i }).click() })
      await waitFor(() => expect(document.querySelector('iframe[src^="/instance-pane/"]')).not.toBeNull(), MINT_WAIT)
      expect(api.connectInstance).not.toHaveBeenCalled()
    } finally {
      vi.useRealTimers()
      vi.mocked(api.listInstances).mockReset()
    }
  })

  it('offers the relay steps, and no frame the crew would refuse, on a pod link host with the relay off', async () => {
    setHostname('kc-pod-7462.localhost', 'http:', '7462')
    vi.mocked(api.listInstances).mockResolvedValue({ ...LIST_WITH_RELAY(false), pod: 'demo' })
    renderWithProviders(<InstancesViewport />, { store: storeWithWarmCd1() })
    expect(await screen.findByText('kirocrew pod exec demo -- config set instances.pane_relay true', {}, MINT_WAIT)).toBeInTheDocument()
    expect(document.querySelector('iframe')).toBeNull()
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
