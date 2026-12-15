import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, waitFor } from '@testing-library/react'
import { renderWithProviders, createTestStore } from '../test/helpers'
import InstancesViewport from './InstancesViewport'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => false) }))
import { isEmbeddedPane } from '../lib/embedded'

vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error {
    status: number
    constructor(status: number, message: string) {
      super(message)
      this.status = status
    }
  },
  api: {
    listInstances: vi.fn().mockResolvedValue({
      instances: [
        {
          id: 'cd-1',
          name: 'Zzq One',
          ssh_host: 'cd-1-alias',
          remote_port: 7777,
          local_port: 7778,
          ttl: '20h',
          remote_bin: '',
          status: { instance_id: 'cd-1', state: 'connected', local_port: 7778, remote_port: 7777 },
        },
      ],
      warm_set_cap: 5,
    }),
    connectInstance: vi.fn().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok' }),
    disconnectInstance: vi.fn().mockResolvedValue({}),
    refreshInstanceToken: vi.fn().mockResolvedValue({ state: 'connected', local_port: 7778, token: 'tok2' }),
  },
}))

import { api } from '../api/client'

/** The needs-a-local-address card is `React.lazy` (`PaneRelayCards`): its first
 *  render waits on that dynamic import, which a cold, instrumented worker can
 *  take longer than `waitFor`'s one-second default to resolve. */
const LAZY_CARD_WAIT = { timeout: 10_000 }

const ORIGIN = 'http://127.0.0.1:7778'

function warmStore(activeId: string | null = 'cd-1') {
  return createTestStore({
    instances: {
      warm: { 'cd-1': { port: 7778, token: 'tok' } },
      activeId,
      mru: ['cd-1'],
      unread: {},
      ready: {},
      host: null,
    },
  })
}

function post(data: unknown, origin = ORIGIN) {
  act(() => {
    window.dispatchEvent(new MessageEvent('message', { data, origin }))
  })
}

describe('InstancesViewport relay listener', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(isEmbeddedPane).mockReturnValue(false)
  })

  it('records an unread count relayed from a warm pane', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'mc-unread-slots', count: 3 })
    expect(store.getState().instances.unread['cd-1']).toBe(3)
  })

  it('rejects a non-finite or negative unread count', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'mc-unread-slots', count: 2 })
    post({ type: 'mc-unread-slots', count: 'zzq' })
    post({ type: 'mc-unread-slots', count: -1 })
    expect(store.getState().instances.unread['cd-1']).toBe(2)
  })

  it('ignores a message from an origin that is not a warm tunnel, and non-object data', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'mc-unread-slots', count: 9 }, 'http://127.0.0.1:9999')
    post({ type: 'mc-unread-slots', count: 9 }, 'https://evil.example')
    post('zzq-string')
    post(null)
    expect(store.getState().instances.unread['cd-1']).toBeUndefined()
  })

  describe('mc-native-notify relay (a pane cannot post an OS banner itself)', () => {
    const CONSTRUCTED: Array<{ title: string; options: NotificationOptions | undefined }> = []
    const INSTANCES: Array<{ onclick: (() => void) | null }> = []
    const ENVELOPE = { type: 'mc-native-notify', v: 1, title: 'Approval required', body: 'Bash', tag: 'kirocrew-approval', silent: true }

    function stubNotification(permission: 'granted' | 'default') {
      class FakeNotification {
        static permission = permission
        static requestPermission = vi.fn()
        onclick: (() => void) | null = null
        constructor(title: string, options?: NotificationOptions) {
          CONSTRUCTED.push({ title, options })
          INSTANCES.push(this)
        }
      }
      vi.stubGlobal('Notification', FakeNotification)
      return FakeNotification
    }

    beforeEach(() => { CONSTRUCTED.length = 0; INSTANCES.length = 0 })
    afterEach(() => { vi.unstubAllGlobals() })

    it('posts the banner for a warm-tunnel origin, title prefixed with the instance name, tag namespaced per id', async () => {
      stubNotification('granted')
      const store = warmStore()
      renderWithProviders(<InstancesViewport />, { store })
      await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())
      await waitFor(() => expect(api.listInstances).toHaveBeenCalled())

      post(ENVELOPE)
      await waitFor(() => expect(CONSTRUCTED).toHaveLength(1))
      expect(CONSTRUCTED[0]).toEqual({
        title: 'Zzq One: Approval required',
        options: { body: 'Bash', tag: 'cd-1:kirocrew-approval', silent: true },
      })
    })

    it('clicking the relayed banner brings that instance\'s tab forward', async () => {
      stubNotification('granted')
      const store = warmStore(null)
      renderWithProviders(<InstancesViewport />, { store })
      await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())
      expect(store.getState().instances.activeId).toBeNull()

      post(ENVELOPE)
      await waitFor(() => expect(INSTANCES).toHaveLength(1))
      act(() => { INSTANCES[0].onclick?.() })
      expect(store.getState().instances.activeId).toBe('cd-1')
    })

    it('ignores the envelope from an unowned loopback port and from a foreign origin', async () => {
      stubNotification('granted')
      const store = warmStore()
      renderWithProviders(<InstancesViewport />, { store })
      await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

      post(ENVELOPE, 'http://127.0.0.1:9999')
      post(ENVELOPE, 'https://evil.example')
      post(ENVELOPE, 'https://127.0.0.1:7778')
      expect(CONSTRUCTED).toHaveLength(0)
    })

    it('ignores a malformed envelope from a trusted origin', async () => {
      stubNotification('granted')
      const store = warmStore()
      renderWithProviders(<InstancesViewport />, { store })
      await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

      post({ ...ENVELOPE, title: 42 })
      post({ ...ENVELOPE, v: 2 })
      post({ ...ENVELOPE, silent: 'no' })
      post({ type: 'mc-native-notify', v: 1 })
      expect(CONSTRUCTED).toHaveLength(0)
    })

    it('posts nothing and never prompts when this frame lacks the grant', async () => {
      const N = stubNotification('default')
      const store = warmStore()
      renderWithProviders(<InstancesViewport />, { store })
      await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

      post(ENVELOPE)
      expect(CONSTRUCTED).toHaveLength(0)
      expect(N.requestPermission).not.toHaveBeenCalled()
    })
  })

  it('re-mints the token when the pane reports an expired session', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'mc-auth-expired' })
    await waitFor(() => expect(api.refreshInstanceToken).toHaveBeenCalledWith('cd-1'))
    await waitFor(() => expect(store.getState().instances.warm['cd-1'].token).toBe('tok2'))
  })

  it('honours a switch request to Local and to a known instance, but not to an unknown id', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'mc-switch-instance', id: null })
    expect(store.getState().instances.activeId).toBeNull()

    post({ type: 'mc-switch-instance', id: 'cd-1' })
    expect(store.getState().instances.activeId).toBe('cd-1')

    post({ type: 'mc-switch-instance', id: 'zzq-unknown' })
    post({ type: 'mc-switch-instance', id: 42 })
    expect(store.getState().instances.activeId).toBe('cd-1')
  })

  it('marks a pane ready when it announces itself', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    expect(store.getState().instances.ready['cd-1']).toBeFalsy()
    post({ type: 'mc-embedded-ready' })
    expect(store.getState().instances.ready['cd-1']).toBe(true)
  })

  it('sanitizes relayed drag gaps and keeps serving later messages', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({
      type: 'mc-drag-gaps',
      gaps: [
        { x: 10, w: 40 },
        { x: -1, w: 10 },
        { x: 5, w: 0 },
        { x: 'zzq', w: 10 },
        null,
        ...Array.from({ length: 64 }, () => ({ x: 1, w: 1 })),
      ],
    })
    post({ type: 'mc-drag-gaps', gaps: 'not-an-array' })

    // Drag strips are Electron-only, so nothing is painted here — the point is
    // that a hostile payload neither throws nor kills the listener.
    expect(document.querySelectorAll('.host-drag-strip')).toHaveLength(0)
    post({ type: 'mc-unread-slots', count: 5 })
    expect(store.getState().instances.unread['cd-1']).toBe(5)
  })

  it('ignores an unrecognised message type', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'zzq-unknown-type', count: 4 })
    expect(store.getState().instances.unread['cd-1']).toBeUndefined()
    expect(store.getState().instances.ready['cd-1']).toBeFalsy()
  })

  it('rate-limits a burst of expiry reports to a single re-mint', async () => {
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })
    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())

    post({ type: 'mc-auth-expired' })
    await waitFor(() => expect(api.refreshInstanceToken).toHaveBeenCalledTimes(1))
    post({ type: 'mc-auth-expired' })
    post({ type: 'mc-auth-expired' })
    await waitFor(() => expect(store.getState().instances.warm['cd-1'].token).toBe('tok2'))
    expect(api.refreshInstanceToken).toHaveBeenCalledTimes(1)
  })
})

describe('InstancesViewport origin embeddability', () => {
  const realLocation = window.location

  function setLocation(href: string) {
    const url = new URL(href)
    Object.defineProperty(window, 'location', {
      configurable: true,
      value: {
        ...realLocation,
        href: url.href,
        protocol: url.protocol,
        hostname: url.hostname,
        host: url.host,
        port: url.port,
        origin: url.origin,
      },
    })
  }

  beforeEach(() => {
    vi.clearAllMocks()
    vi.mocked(isEmbeddedPane).mockReturnValue(false)
    // A non-loopback viewport probes its front once (useRelayFrontProbe). No
    // answer here, so the verdict is unknown and the card reads as before.
    const realFetch = globalThis.fetch
    vi.stubGlobal('fetch', (input: RequestInfo | URL, init?: RequestInit) => (
      input === '/api/health' ? Promise.reject(new TypeError('Failed to fetch')) : realFetch(input, init)
    ))
  })

  afterEach(() => {
    Object.defineProperty(window, 'location', { configurable: true, value: realLocation })
    vi.unstubAllGlobals()
  })

  it('mounts no pane iframe on a non-loopback origin and shows the honest card', async () => {
    // A dashboard served on a reverse proxy / tunnel origin: the browser's CSP
    // frame-src refuses the loopback pane, so mounting it would only arm the 15s
    // watchdog and end at a misleading "the tunnel looks connected" error.
    setLocation('https://dash.example.com/')
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })

    await waitFor(() =>
      expect(document.body.textContent).toContain('Allow opening remote crews from this address'),
      LAZY_CARD_WAIT,
    )
    // No doomed iframe, no timeout-error card.
    expect(document.querySelector('iframe')).toBeNull()
    expect(document.querySelector('[data-testid="instances-viewport-timeout-error"]')).toBeNull()
  })

  it('mounts the pane iframe on a loopback origin as before', async () => {
    setLocation('http://127.0.0.1:7778/')
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })

    await waitFor(() => expect(document.querySelector('iframe')).not.toBeNull())
    expect(document.body.textContent).not.toContain('Allow opening remote crews from this address')
  })

  it('keeps the pane src on http even under an https loopback parent (plain-http forwarded port)', async () => {
    // The SSH-forwarded gateway port speaks plain http; http://localhost is a
    // trustworthy origin exempt from mixed-content blocking, so minting https
    // here would fail the TLS handshake and never load.
    setLocation('https://localhost:7778/')
    const store = warmStore()
    renderWithProviders(<InstancesViewport />, { store })

    const iframe = await waitFor(() => {
      const el = document.querySelector('iframe')
      expect(el).not.toBeNull()
      return el as HTMLIFrameElement
    })
    expect(iframe.getAttribute('src')).toMatch(/^http:\/\/localhost:7778\/\?token=/)
  })

  it('shows the honest card for the loopback origins the CSP does not admit (::1, https *.localhost)', async () => {
    for (const href of ['https://kirocrew.localhost:7778/', 'http://[::1]:7778/']) {
      setLocation(href)
      const store = warmStore()
      const { unmount } = renderWithProviders(<InstancesViewport />, { store })
      await waitFor(() =>
        expect(document.body.textContent).toContain('Allow opening remote crews from this address'),
        LAZY_CARD_WAIT,
      )
      expect(document.querySelector('iframe')).toBeNull()
      unmount()
    }
  })

  it('shows the card (not a blank window) when a remote tab is active but nothing is warm yet', async () => {
    // Regression: clicking a remote crew sets activeId before the connect
    // mutation populates `warm` (useSelectInstance dispatches setActiveId then
    // mutates). On a non-loopback origin that leaves warmIds empty with the
    // card due — the empty-warm early return must not blank the window, and the
    // loading overlay must not paint over the card once warm arrives.
    setLocation('https://dash.example.com/')
    const store = createTestStore({
      instances: {
        warm: {},
        activeId: 'cd-1',
        mru: ['cd-1'],
        unread: {},
        ready: {},
        host: null,
      },
    })
    renderWithProviders(<InstancesViewport />, { store })

    await waitFor(() =>
      expect(document.body.textContent).toContain('Allow opening remote crews from this address'),
      LAZY_CARD_WAIT,
    )
    // The card renders (viewport did not take the empty-warm `return null`
    // path that blanked the window), with no doomed iframe mounted.
    expect(document.querySelector('iframe')).toBeNull()
  })
})

