import { describe, expect, it } from 'vitest'
import { isPodLinkHost, isUntaggedPodLinkHost } from './loopbackHost'

// `useKasLogin`'s browser sign-in (the loopback redirect) and `appWebOrigin` read a pod page
// as served from this computer through `isUntaggedPodLinkHost`: a tagged link is an app's
// host pod behind a forward, so it takes the device flow and opens no framed app origin.
describe('isUntaggedPodLinkHost', () => {
  it('reads the port-only link name alone, on that port only', () => {
    expect(isUntaggedPodLinkHost('kc-pod-7462.localhost', '7462')).toBe(true)
    expect(isUntaggedPodLinkHost('KC-POD-80.localhost', '')).toBe(true)
    expect(isUntaggedPodLinkHost('kc-pod-7462-3f9a01bc77de.localhost', '7462')).toBe(false)
    expect(isUntaggedPodLinkHost('kc-pod-7462.localhost', '7463')).toBe(false)
  })
})

describe('isPodLinkHost', () => {
  it('reads the port-only link name and a tagged one, on that port only', () => {
    expect(isPodLinkHost('kc-pod-7462.localhost', '7462')).toBe(true)
    expect(isPodLinkHost('kc-pod-7462-3f9a01bc77de.localhost', '7462')).toBe(true)
    expect(isPodLinkHost('KC-POD-7462-3F9A01BC77DE.localhost', '7462')).toBe(true)
    expect(isPodLinkHost('kc-pod-7462-3f9a01bc77de.localhost', '7463')).toBe(false)
    expect(isPodLinkHost('kc-pod-80-3f9a01bc77de.localhost', '')).toBe(true)
  })

  it.each([
    ['a tag over 16 characters', `kc-pod-7462-${'a'.repeat(17)}.localhost`],
    ['a tag with another character', 'kc-pod-7462-a_b.localhost'],
    ['an empty tag', 'kc-pod-7462-.localhost'],
    ['a deeper name', 'x.kc-pod-7462-ab.localhost'],
    ['another loopback name', 'box.localhost'],
  ])('refuses %s', (_what, hostname) => {
    expect(isPodLinkHost(hostname, '7462')).toBe(false)
  })

  it('refuses a port that is not one', () => {
    expect(isPodLinkHost('kc-pod-0.localhost', '0')).toBe(false)
    expect(isPodLinkHost('kc-pod-abc.localhost', 'abc')).toBe(false)
  })
})
