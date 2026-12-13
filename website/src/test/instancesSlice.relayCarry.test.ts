/**
 * A writer that knows nothing of the pane relay (a background token refresh)
 * hands `setWarm` a bare `{port, token}`. On the same port a loaded relay pane
 * keeps its capability and its readiness, so it is neither unmounted nor
 * reloaded. Only a writer that names the capability key (the reconnect card)
 * clears it.
 */
import { describe, it, expect } from 'vitest'

import reducer, { setPaneReady, setWarm, type WarmConn } from '../store/instancesSlice'

const relayed: WarmConn = {
  port: 5000,
  token: 'old',
  relayCapability: 'cap',
  relayCapabilityPort: 5000,
  relayCapabilityGeneration: 1,
  relayCapabilityExpiresAt: 10,
  relayCapabilityHardExpiresAt: 20,
}

function loaded() {
  let state = reducer(undefined, setWarm({ id: 'c1', conn: relayed }))
  state = reducer(state, setPaneReady('c1'))
  return state
}

describe('setWarm and a relayed pane', () => {
  it('keeps the capability and readiness through a same-port token refresh', () => {
    const state = reducer(loaded(), setWarm({ id: 'c1', conn: { port: 5000, token: 'new' } }))
    expect(state.warm.c1.token).toBe('new')
    expect(state.warm.c1.relayCapability).toBe('cap')
    expect(state.warm.c1.relayCapabilityGeneration).toBe(1)
    expect(state.ready?.c1).toBeTruthy()
  })

  it('keeps the pane and raises Reconnect when an auto-reconnect lands on a new port', () => {
    const state = reducer(loaded(), setWarm({ id: 'c1', conn: { port: 6000, token: 'new' } }))
    expect(state.warm.c1.port).toBe(6000)
    expect(state.warm.c1.relayCapability).toBe('cap')
    expect(state.warm.c1.relayReconnectNeeded).toBe(true)
    expect(state.ready?.c1).toBeTruthy()
  })

  it('keeps the pane through a connect that reuses its token (keepTokenIfPortUnchanged)', () => {
    const state = reducer(
      loaded(),
      setWarm({ id: 'c1', conn: { port: 5000, token: 'other' }, keepTokenIfPortUnchanged: true }),
    )
    expect(state.warm.c1.relayCapability).toBe('cap')
    expect(state.warm.c1.relayReconnectNeeded).toBeFalsy()
    expect(state.ready?.c1).toBeTruthy()
  })

  it('clears them when the writer names the key (the reconnect card)', () => {
    const state = reducer(
      loaded(),
      setWarm({ id: 'c1', conn: { ...relayed, relayCapability: undefined } }),
    )
    expect(state.warm.c1.relayCapability).toBeUndefined()
    expect(state.ready?.c1).toBeFalsy()
  })
})

describe('a background relay write and recency', () => {
  it('keeps the pane in its place in mru, so eviction still picks the least visited one', () => {
    let state = reducer(undefined, setWarm({ id: 'b', conn: relayed }))
    state = reducer(state, setWarm({ id: 'a', conn: relayed }))
    expect(state.mru).toEqual(['a', 'b'])
    state = reducer(state, setWarm({ id: 'b', conn: { ...relayed, relayCapabilityExpiresAt: 30 }, keepRecency: true }))
    expect(state.mru).toEqual(['a', 'b'])
    expect(state.warm.b.relayCapabilityExpiresAt).toBe(30)
  })

  it('still adds a pane that was never in mru', () => {
    const state = reducer(undefined, setWarm({ id: 'n', conn: relayed, keepRecency: true }))
    expect(state.mru).toEqual(['n'])
  })
})
