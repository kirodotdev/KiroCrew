/**
 * usePaneRelayCapability lifecycle (RFC rfc-remote-crew-pane-relay): a same-port
 * forward rebuild (new `connected_at`) is a new generation, and a capability at
 * its one-hour hard deadline waits for the person instead of navigating the pane.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { renderHook, waitFor, act } from '@testing-library/react'
import { useRef, type MutableRefObject } from 'react'

import { api } from '../api/client'
import type { InstanceView } from '../api/client/instances'
import { usePaneRelayCapability } from '../components/usePaneRelayCapability'
import type { WarmConn } from '../store/instancesSlice'

// Each wait crosses a mocked mint or renew promise and the store update it
// dispatches; an explicit budget rather than the default 1 s.
const MINT_WAIT = { timeout: 5000 }

vi.mock('../api/client', () => ({
  api: {
    mintPaneRelayCapability: vi.fn(),
    renewPaneRelayCapability: vi.fn(),
  },
}))

const dispatch = vi.fn()

afterEach(() => {
  vi.useRealTimers()
})

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] })
  vi.setSystemTime(now)
  vi.clearAllMocks()
  vi.mocked(api.mintPaneRelayCapability).mockResolvedValue({
    capability: 'new-cap', expires_in_secs: 900, hard_expires_in_secs: 3600, forward_generation: 2,
  })
  vi.mocked(api.renewPaneRelayCapability).mockResolvedValue({
    capability: 'cap', expires_in_secs: 900, hard_expires_in_secs: 3000, forward_generation: 1,
  })
})

function instance(gen: number): InstanceView[] {
  return [{ id: 'c1', status: { instance_id: 'c1', state: 'connected', local_port: 5000, connected_at: gen } } as InstanceView]
}

function useLifecycle(warm: Record<string, WarmConn>, instances: InstanceView[]) {
  const warmRef = useRef(warm) as MutableRefObject<Record<string, WarmConn>>
  warmRef.current = warm
  return usePaneRelayCapability(warm, warmRef, true, dispatch as never, instances)
}

// One pinned clock: only Date is faked, so waitFor keeps its real timers.
const now = Date.UTC(2026, 0, 1)
const fresh: WarmConn = {
  port: 5000,
  token: 't',
  relayCapability: 'cap',
  relayCapabilityPort: 5000,
  relayCapabilityGeneration: 1,
  relayCapabilityExpiresAt: now + 600_000,
  relayCapabilityHardExpiresAt: now + 3_000_000,
}

function lastConn(): WarmConn | undefined {
  const calls = dispatch.mock.calls
  return calls.length ? (calls[calls.length - 1][0].payload.conn as WarmConn) : undefined
}

describe('usePaneRelayCapability lifecycle', () => {
  it('leaves a fresh capability of the reported generation alone', async () => {
    renderHook(() => useLifecycle({ c1: fresh }, instance(1)))
    await act(async () => {})
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
    expect(api.renewPaneRelayCapability).not.toHaveBeenCalled()
  })

  it('asks to reconnect when the forward was rebuilt on the SAME port', async () => {
    renderHook(() => useLifecycle({ c1: fresh }, instance(2)))
    await waitFor(() => expect(lastConn()?.relayReconnectNeeded).toBe(true), MINT_WAIT)
    // The loaded pane is not navigated on its own: no replacement is minted.
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
    expect(lastConn()?.relayCapability).toBe('cap')
  })

  it('mints a first capability bound to the reported generation', async () => {
    const unminted: WarmConn = { port: 5000, token: 't' }
    renderHook(() => useLifecycle({ c1: unminted }, instance(2)))
    await waitFor(() => expect(lastConn()?.relayCapability).toBe('new-cap'), MINT_WAIT)
    expect(lastConn()?.relayCapabilityGeneration).toBe(2)
  })

  it('keeps the capability when a renewal fails, so the pane is not reloaded', async () => {
    vi.mocked(api.renewPaneRelayCapability).mockRejectedValue(new Error('network'))
    const due: WarmConn = { ...fresh, relayCapabilityExpiresAt: now + 30_000 }
    renderHook(() => useLifecycle({ c1: due }, instance(1)))
    await waitFor(() => expect(api.renewPaneRelayCapability).toHaveBeenCalledTimes(1), MINT_WAIT)
    await act(async () => {})
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalled()
  })

  it('records a refused mint for the pane to show, and does not ask again on its own', async () => {
    vi.mocked(api.mintPaneRelayCapability).mockRejectedValue(new Error('the remote crew runs another version'))
    const unminted: WarmConn = { port: 5000, token: 't' }
    const { rerender } = renderHook(({ w }) => useLifecycle(w, instance(1)), { initialProps: { w: { c1: unminted } } })
    await waitFor(() => expect(lastConn()?.relayMintError).toBe('the remote crew runs another version'), MINT_WAIT)
    vi.mocked(api.mintPaneRelayCapability).mockClear()
    rerender({ w: { c1: lastConn() as WarmConn } })
    await act(async () => {})
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
  })

  it('asks again after Retry clears the refusal', async () => {
    const refused: WarmConn = { port: 5000, token: 't', relayMintError: 'refused' }
    const { result } = renderHook(() => useLifecycle({ c1: refused }, instance(1)))
    act(() => result.current.retryRelayMint('c1'))
    expect(lastConn()?.relayMintError).toBeUndefined()
  })

  it('drops a mint answered for another generation than the one now reported', async () => {
    vi.mocked(api.mintPaneRelayCapability).mockResolvedValue({
      capability: 'stale-cap', expires_in_secs: 900, hard_expires_in_secs: 3600, forward_generation: 1,
    })
    renderHook(() => useLifecycle({ c1: { port: 5000, token: 't' } }, instance(2)))
    await waitFor(() => expect(api.mintPaneRelayCapability).toHaveBeenCalledTimes(1), MINT_WAIT)
    await act(async () => {})
    expect(dispatch).not.toHaveBeenCalled()
  })

  it('waits for the person at the hard deadline instead of navigating the pane', async () => {
    const expired: WarmConn = {
      ...fresh, relayCapabilityExpiresAt: now - 1000, relayCapabilityHardExpiresAt: now - 1000,
    }
    renderHook(() => useLifecycle({ c1: expired }, instance(1)))
    await waitFor(() => expect(lastConn()?.relayReconnectNeeded).toBe(true), MINT_WAIT)
    expect(lastConn()?.relayCapability).toBe('cap')
    expect(api.mintPaneRelayCapability).not.toHaveBeenCalled()
  })

  it('reconnect clears the capability so a fresh one is minted', async () => {
    const expired: WarmConn = {
      ...fresh, relayCapabilityExpiresAt: now - 1000, relayCapabilityHardExpiresAt: now - 1000,
      relayReconnectNeeded: true,
    }
    const { result } = renderHook(() => useLifecycle({ c1: expired }, instance(1)))
    act(() => result.current.reconnectRelayPane('c1'))
    expect(lastConn()?.relayCapability).toBeUndefined()
    expect(lastConn()?.relayReconnectNeeded).toBe(false)
  })
})
