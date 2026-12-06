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
    // No capability yet -> not relayed -> targeted at its loopback origin.
    expect(result.current.isRelayPaneId('cd-1')).toBe(false)
    expect(result.current.paneTargetOrigin('cd-1', 7778)).toBe('https://dash.example:7778')
    Object.defineProperty(window, 'location', { configurable: true, value: origLocation })
  })
})
