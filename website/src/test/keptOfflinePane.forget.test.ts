/**
 * A kept pane's hold belongs to its iframe: once that iframe is gone (evicted
 * by the warm cap), a replacement on the same port must load the new mint and
 * announce readiness itself, so the load watchdog still covers it.
 */
import { describe, it, expect, vi } from 'vitest'
import { armHold, forgetKept, holdKeptSrc, releaseKept, settleRecoveryMint } from '../components/KeptOfflinePane'
import { connectInstanceInto } from '../lib/connectInstance'
import { api } from '../api/client'

const refs = () => ({ hold: {} as Record<string, string>, until: {} as Record<string, number>, heldReady: {} as Record<string, string>, recovering: {} as Record<string, true | string> })
const cached = { load: '7779|old||0', src: 'http://127.0.0.1:7779/?t=old' }

describe('forgetKept', () => {
  it('a held pane keeps its src across a same-port mint', () => {
    const kept = refs()
    kept.hold.p = cached.src
    expect(holdKeptSrc(kept, 'p', cached, '7779|new||0', 7779, 0, false)).toEqual({ load: '7779|new||0', src: cached.src })
    expect(kept.heldReady.p).toBe(cached.src)
  })

  it('once its iframe detaches, a replacement on the same port navigates and is not marked ready', () => {
    const kept = refs()
    kept.hold.p = cached.src
    kept.until.p = Number.MAX_SAFE_INTEGER
    kept.heldReady.p = cached.src
    forgetKept(kept, 'p')
    expect(holdKeptSrc(kept, 'p', cached, '7779|new||0', 7779, 0, false)).toBeNull()
    expect(kept.heldReady.p).toBeUndefined()
    expect(kept.until.p).toBeUndefined()
  })
})

describe('auth-recovery mint', () => {
  it('navigates only for the load carrying the token the recovery committed', () => {
    const kept = refs()
    releaseKept(kept, 'p')
    settleRecoveryMint(kept, 'p', 'fresh')
    expect(holdKeptSrc(kept, 'p', cached, '7779|fresh||0', 7779, 0, false)).toBeNull()
    expect(kept.recovering.p).toBeUndefined()
  })

  it('leaves no recovery behind when its mint committed nothing, so a later reconnect of a kept page is held', () => {
    const kept = refs()
    releaseKept(kept, 'p')
    settleRecoveryMint(kept, 'p', null)
    expect(kept.recovering.p).toBeUndefined()
    kept.hold.p = cached.src
    expect(holdKeptSrc(kept, 'p', cached, '7779|later||0', 7779, 0, false)).toEqual({ load: '7779|later||0', src: cached.src })
  })
})

describe('a connect still waiting on its credential', () => {
  // Any connect path (the card's Reconnect, a select, an auto-connect): the
  // same-port result can land after the grace, and must still be held.
  it('keeps the hold past the grace until the connect settles, then lets it lapse', async () => {
    let settle!: (v: unknown) => void
    vi.spyOn(api, 'connectInstance').mockImplementation(() => new Promise(r => { settle = r }) as never)
    const kept = refs()
    kept.hold.p = cached.src
    kept.until.p = 1 // the grace ran out while the credential was still being minted
    const connecting = connectInstanceInto(vi.fn() as never, 'p', 'select')
    expect(holdKeptSrc(kept, 'p', cached, '7779|late||0', 7779, 0, false)).toEqual({ load: '7779|late||0', src: cached.src })
    settle({ state: 'disconnected' })
    await connecting
    expect(holdKeptSrc(kept, 'p', cached, '7779|later||0', 7779, 0, false)).toBeNull()
  })

  it('a Reconnect whose settle callback never ran leaves nothing that stops the hold lapsing', () => {
    const kept = refs()
    armHold(kept, 'p', cached.src) // its disarm is never called (the observer was reset)
    kept.until.p = 1
    expect(holdKeptSrc(kept, 'p', cached, '7779|refreshed||0', 7779, 0, false)).toBeNull()
  })
})
