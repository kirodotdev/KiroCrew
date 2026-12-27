/**
 * A kept pane's hold belongs to its iframe: once that iframe is gone (evicted
 * by the warm cap), a replacement on the same port must load the new mint and
 * announce readiness itself, so the load watchdog still covers it.
 */
import { describe, it, expect } from 'vitest'
import { armHold, forgetKept, holdKeptSrc, releaseKept, settleRecoveryMint } from '../components/KeptOfflinePane'

const refs = () => ({ hold: {} as Record<string, string>, until: {} as Record<string, number>, heldReady: {} as Record<string, string>, recovering: {} as Record<string, true | string>, pending: {} as Record<string, true> })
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

describe('card Reconnect', () => {
  it('keeps its hold past the grace while the reconnect is outstanding, and lets it lapse once settled', () => {
    const kept = refs()
    const disarm = armHold(kept, 'p', cached.src)
    kept.until.p = 1 // the grace ran out while the credential was still being minted
    expect(holdKeptSrc(kept, 'p', cached, '7779|late||0', 7779, 0, false)).toEqual({ load: '7779|late||0', src: cached.src })
    disarm()
    kept.hold.p = cached.src
    expect(holdKeptSrc(kept, 'p', cached, '7779|later||0', 7779, 0, false)).toBeNull()
  })
})
