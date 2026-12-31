/**
 * usePaneRelayCapability handles (RFC rfc-remote-crew-pane-relay): isRelayPaneId
 * and the downward postMessage targetOrigin. The mint/renew effect is exercised
 * end to end in InstancesViewport.relay.test.tsx; here we pin the two handles,
 * including the regression Opus pass-4 asked for -- a DIRECT pane is targeted at
 * its exact loopback origin, never the wildcard.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useRef, type MutableRefObject } from 'react'

import { usePaneRelayCapability } from '../components/usePaneRelayCapability'
import type { WarmConn } from '../store/instancesSlice'

vi.mock('../api/client', () => ({
  api: {
    mintPaneRelayCapability: vi.fn().mockResolvedValue(null),
    renewPaneRelayCapability: vi.fn().mockResolvedValue(null),
  },
}))

const dispatch = vi.fn()

function setHostname(hostname: string, protocol = 'https:') {
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...window.location, hostname, protocol, origin: `${protocol}//${hostname}` },
  })
}

const origLocation = window.location

beforeEach(() => {
  vi.clearAllMocks()
})

function useHandles(warm: Record<string, WarmConn>, paneRelayAvailable: boolean) {
  const warmRef = useRef(warm) as MutableRefObject<Record<string, WarmConn>>
  warmRef.current = warm
  return usePaneRelayCapability(warm, warmRef, paneRelayAvailable, dispatch as never)
}

describe('usePaneRelayCapability handles', () => {
  it('targets a DIRECT pane at its exact loopback origin, never the wildcard', () => {
    setHostname('localhost', 'http:')
    // Relay NOT available (loopback origin) -> every pane is direct.
    const warm = { 'cd-1': { port: 7778, token: 't' } as WarmConn }
    const { result } = renderHook(() => useHandles(warm, false))
    expect(result.current.isRelayPaneId('cd-1')).toBe(false)
    expect(result.current.paneTargetOrigin('cd-1', 7778)).toBe('http://localhost:7778')
    // A direct pane is answered at the exact origin its message came from, even
    // when that loopback name differs from the page's own hostname.
    expect(result.current.replyOrigin('cd-1', 'http://127.0.0.1:7778')).toBe('http://127.0.0.1:7778')
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  })

  it('targets a direct pane under an https loopback hub at the http origin it is served from', () => {
    setHostname('127.0.0.1', 'https:')
    const warm = { 'cd-1': { port: 7778, token: 't' } as WarmConn }
    const { result } = renderHook(() => useHandles(warm, false))
    expect(result.current.paneTargetOrigin('cd-1', 7778)).toBe('http://127.0.0.1:7778')
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  })

  it('targets a RELAY pane with the wildcard (opaque sandbox has no tuple origin)', () => {
    setHostname('dash.example', 'https:')
    // Relay available + a minted capability -> this pane is relayed (opaque).
    const warm = {
      'cd-1': { port: 7778, token: 't', relayCapability: 'cap-x', relayCapabilityPort: 7778 } as WarmConn,
    }
    const { result } = renderHook(() => useHandles(warm, true))
    expect(result.current.isRelayPaneId('cd-1')).toBe(true)
    expect(result.current.paneTargetOrigin('cd-1', 7778)).toBe('*')
    // A REPLY to a relay pane must not go to its event origin ("null" is no valid
    // targetOrigin); it goes to '*' for that one frame.
    expect(result.current.replyOrigin('cd-1', 'null')).toBe('*')
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  })

  it('treats a warm pane with no capability as direct even when the relay is on', () => {
    setHostname('dash.example', 'https:')
    const warm = { 'cd-1': { port: 7778, token: 't' } as WarmConn }
    const { result } = renderHook(() => useHandles(warm, true))
    // No capability yet -> not relayed -> targeted at its loopback origin, which
    // is plain http whatever the hub's scheme (loopbackPaneUrl).
    expect(result.current.isRelayPaneId('cd-1')).toBe(false)
    expect(result.current.paneTargetOrigin('cd-1', 7778)).toBe('http://dash.example:7778')
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  })
})

/** A message from *source*, as the pane's window posts it. jsdom loads no frame
 *  document, so a frame's window is a stand-in set on the element itself. */
function fromPane(source: object, data: unknown): MessageEvent {
  const e = new MessageEvent('message', { origin: 'null', data })
  Object.defineProperty(e, 'source', { value: source })
  return e
}

function paneFrame(src: string) {
  const frame = document.createElement('iframe')
  frame.src = src
  const win = { postMessage: vi.fn() }
  Object.defineProperty(frame, 'contentWindow', { value: win })
  document.body.appendChild(frame)
  return { frame, win }
}

describe('usePaneRelayCapability draft mirror', () => {
  it("keeps a pane's last draft save that arrives after its frame was removed", async () => {
    const { DRAFTS_MESSAGE, DRAFTS_REQUEST, DRAFTS_SEED, HOST_COPY_PREFIX } = await import('../lib/paneDraftMirror')
    const warm = { crew: { port: 7778, token: 't', relayCapability: 'CAP' } as WarmConn }
    renderHook(() => useHandles(warm, true))
    const { frame, win } = paneFrame('/instance-pane/CAP/chat')
    // The pane's boot request attributes its window to the crew.
    window.dispatchEvent(fromPane(win, { type: DRAFTS_REQUEST, v: 1 }))
    expect(win.postMessage).toHaveBeenCalledWith(expect.objectContaining({ type: DRAFTS_SEED }), '*')
    // The host evicts the pane; its pagehide save lands after the frame is gone.
    frame.remove()
    const drafts = { local: { 'mc-chat-drafts': '{"s1":"last words"}' }, session: {} }
    window.dispatchEvent(fromPane(win, { type: DRAFTS_MESSAGE, v: 1, drafts }))
    expect(JSON.parse(window.sessionStorage.getItem(`${HOST_COPY_PREFIX}crew`) ?? 'null')).toEqual(drafts)
    window.sessionStorage.removeItem(`${HOST_COPY_PREFIX}crew`)
  })

  it('never attributes a window it never saw while its frame was present', async () => {
    const { DRAFTS_MESSAGE, HOST_COPY_PREFIX } = await import('../lib/paneDraftMirror')
    const warm = { crew: { port: 7778, token: 't', relayCapability: 'CAP' } as WarmConn }
    renderHook(() => useHandles(warm, true))
    const stranger = { postMessage: vi.fn() }
    const drafts = { local: { 'mc-chat-drafts': 'x' }, session: {} }
    window.dispatchEvent(fromPane(stranger, { type: DRAFTS_MESSAGE, v: 1, drafts }))
    expect(window.sessionStorage.getItem(`${HOST_COPY_PREFIX}crew`)).toBeNull()
  })
})
