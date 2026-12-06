/**
 * The caller channel opens tolerantly: a relayed remote pane is an opaque-origin
 * document where `new BroadcastChannel(...)` throws `SecurityError`, and that throw
 * would abort `api/client.ts` evaluation before React mounts (a blank pane).
 */
import { afterEach, describe, expect, it, vi } from 'vitest'

import { announceCallerChange, openCallerChannel } from './callerChannel'

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('openCallerChannel', () => {
  it('returns null instead of throwing when the origin is opaque', () => {
    vi.stubGlobal(
      'BroadcastChannel',
      class {
        constructor() {
          throw new DOMException('opaque origin', 'SecurityError')
        }
      },
    )
    expect(openCallerChannel()).toBeNull()
  })

  it('returns null where the platform has no BroadcastChannel', () => {
    vi.stubGlobal('BroadcastChannel', undefined)
    expect(openCallerChannel()).toBeNull()
  })

  it('opens the shared channel when the platform allows it', () => {
    const names: string[] = []
    vi.stubGlobal(
      'BroadcastChannel',
      class {
        constructor(name: string) {
          names.push(name)
        }
      },
    )
    expect(openCallerChannel()).not.toBeNull()
    expect(names).toEqual(['kirocrew-caller-changed'])
  })
})

describe('announceCallerChange', () => {
  it('does nothing for a null channel', () => {
    expect(() => announceCallerChange(null)).not.toThrow()
  })

  it('swallows a post the channel refuses', () => {
    const channel = {
      postMessage() {
        throw new DOMException('closed', 'InvalidStateError')
      },
    } as unknown as BroadcastChannel
    expect(() => announceCallerChange(channel)).not.toThrow()
  })
})
