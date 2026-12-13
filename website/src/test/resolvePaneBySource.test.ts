/**
 * Pane-message attribution by sending-window identity (RFC rfc-remote-crew-pane-relay).
 *
 * On the relay path every pane shares the ONE hub origin, so `event.origin`
 * cannot tell two panes apart and a self-reported id could be forged. The parent
 * attributes a message by `event.source === the pane iframe's contentWindow`,
 * which a different pane cannot forge, and checks the origin as a second
 * condition. These tests pin:
 *
 *  - a message from relay pane A is attributed to A, never to B;
 *  - a message from a window that is not a warm pane iframe is dropped;
 *  - a relay pane's message from the WRONG origin (not the hub) is dropped;
 *  - a direct (loopback) pane is attributed by its own contentWindow and its
 *    loopback origin, unchanged from before.
 */
import { describe, it, expect } from 'vitest'

import { resolvePaneBySource } from '../lib/tunnelOrigin'

const HUB = 'https://dash.example'

// A stand-in Window: only identity matters, so a plain unique object suffices.
function win(): Window {
  return {} as unknown as Window
}

function frames(entries: Array<[string, Window | null]>): Map<string, { contentWindow: Window | null }> {
  return new Map(entries.map(([id, cw]) => [id, { contentWindow: cw }]))
}

// No direct (loopback) panes unless a test builds one.
const NO_PORTS = new Map<number, string>()

describe('resolvePaneBySource', () => {
  it('attributes a relay pane message to the sending pane, not a sibling', () => {
    const a = win()
    const b = win()
    const map = frames([['cd-a', a], ['cd-b', b]])
    const isRelay = () => true
    // A relay pane is an opaque sandbox, so both panes post origin "null"; the
    // sending WINDOW tells them apart, not the (identical) origin.
    expect(resolvePaneBySource(a, 'null', map, NO_PORTS, isRelay)).toBe('cd-a')
    expect(resolvePaneBySource(b, 'null', map, NO_PORTS, isRelay)).toBe('cd-b')
  })

  it('drops a message from a window that is not a warm pane iframe', () => {
    const a = win()
    const stranger = win()
    const map = frames([['cd-a', a]])
    expect(resolvePaneBySource(stranger, 'null', map, NO_PORTS, () => true)).toBeNull()
    // A null/absent source is dropped too.
    expect(resolvePaneBySource(null, 'null', map, NO_PORTS, () => true)).toBeNull()
    expect(resolvePaneBySource(undefined, 'null', map, NO_PORTS, () => true)).toBeNull()
  })

  it('accepts a relay pane only from the opaque null origin', () => {
    const a = win()
    const map = frames([['cd-a', a]])
    // The relay pane is served under a CSP sandbox with no allow-same-origin, so
    // its postMessage origin is the opaque string "null". That resolves.
    expect(resolvePaneBySource(a, 'null', map, NO_PORTS, () => true)).toBe('cd-a')
    // Source matches, but a NON-null (tuple) origin on a relay pane is wrong --
    // the opaque sandbox never produces one -- so it is refused (defense in depth).
    expect(resolvePaneBySource(a, 'https://hub.example', map, NO_PORTS, () => true)).toBeNull()
    expect(resolvePaneBySource(a, 'https://evil.example', map, NO_PORTS, () => true)).toBeNull()
  })

  it('attributes a direct loopback pane only by ITS OWN port', () => {
    const a = win()
    const map = frames([['cd-a', a]])
    const isRelay = () => false
    // cd-a is served on port 7778; its own loopback origin resolves.
    const ports = new Map<number, string>([[7778, 'cd-a']])
    expect(resolvePaneBySource(a, 'http://127.0.0.1:7778', map, ports, isRelay)).toBe('cd-a')
    expect(resolvePaneBySource(a, 'http://localhost:7778', map, ports, isRelay)).toBe('cd-a')
    // A loopback origin for a DIFFERENT port is refused even though the source
    // window matches cd-a -- the regression this guards: A navigated to another
    // port must not carry that port's identity.
    expect(resolvePaneBySource(a, 'http://127.0.0.1:9999', map, ports, isRelay)).toBeNull()
    // A non-loopback origin for a direct pane is dropped.
    expect(resolvePaneBySource(a, HUB, map, ports, isRelay)).toBeNull()
  })

  it('does not attribute pane B\u2019s port-origin to pane A for a direct pane', () => {
    // Two direct panes. A's window sends, but the message carries B's port origin
    // (A navigated to B's port). It must NOT be attributed to A or to B.
    const a = win()
    const b = win()
    const map = frames([['cd-a', a], ['cd-b', b]])
    const ports = new Map<number, string>([[7778, 'cd-a'], [7779, 'cd-b']])
    const isRelay = () => false
    expect(resolvePaneBySource(a, 'http://127.0.0.1:7779', map, ports, isRelay)).toBeNull()
    // Each pane from its own port still resolves.
    expect(resolvePaneBySource(a, 'http://127.0.0.1:7778', map, ports, isRelay)).toBe('cd-a')
    expect(resolvePaneBySource(b, 'http://127.0.0.1:7779', map, ports, isRelay)).toBe('cd-b')
  })

  it('ignores an iframe entry with no contentWindow', () => {
    const a = win()
    const map = frames([['cd-detached', null], ['cd-a', a]])
    // A detached iframe (null contentWindow) never matches a real source.
    expect(resolvePaneBySource(a, 'null', map, NO_PORTS, () => true)).toBe('cd-a')
    expect(resolvePaneBySource(null, 'null', map, NO_PORTS, () => true)).toBeNull()
  })
})
