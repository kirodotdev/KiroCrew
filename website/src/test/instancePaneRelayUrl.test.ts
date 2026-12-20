import { describe, expect, it } from 'vitest'

import { loopbackPaneUrl, relayPaneUrl } from '../utils/instancePaneRelayUrl'

describe('loopbackPaneUrl', () => {
  it('builds the same loopback URL the pane has always loaded', () => {
    expect(loopbackPaneUrl('localhost', { port: 7778, token: 'tkn' })).toBe(
      'http://localhost:7778/?token=tkn',
    )
  })

  it('uses the dashboard hostname, not a hardcoded loopback', () => {
    expect(loopbackPaneUrl('127.0.0.1', { port: 5476, token: 'a b' })).toBe(
      'http://127.0.0.1:5476/?token=a%20b',
    )
  })

  it('appends the pane slot hint after the token', () => {
    expect(loopbackPaneUrl('localhost', { port: 7778, token: 't', slot: 's1' })).toBe(
      'http://localhost:7778/?token=t&lastSid=s1',
    )
  })

  it.each([
    [undefined, 'http://localhost:7778/?token=t&safe=1'],
    ['s1', 'http://localhost:7778/?token=t&lastSid=s1&safe=1'],
  ])('carries a safe reload into the pane (slot %s)', (slot, url) => {
    expect(loopbackPaneUrl('localhost', { port: 7778, token: 't', slot, safe: true })).toBe(url)
  })
})

describe('relayPaneUrl', () => {
  it('is a root-relative URL under the capability prefix with no token', () => {
    expect(relayPaneUrl({ capability: 'CAP123' })).toBe('/instance-pane/CAP123/')
  })

  it('carries the pane slot as a query, never a token', () => {
    const url = relayPaneUrl({ capability: 'CAP123', slot: 's1' })
    expect(url).toBe('/instance-pane/CAP123/?lastSid=s1')
    expect(url).not.toContain('token')
  })

  it.each([
    [undefined, '/instance-pane/CAP123/?safe=1'],
    ['s1', '/instance-pane/CAP123/?lastSid=s1&safe=1'],
  ])('carries a safe reload into the pane (slot %s)', (slot, url) => {
    expect(relayPaneUrl({ capability: 'CAP123', slot, safe: true })).toBe(url)
  })

  it('percent-encodes the capability so it cannot split the path', () => {
    // token_urlsafe never emits these, but the contract must hold regardless.
    expect(relayPaneUrl({ capability: 'a/b?c' })).toBe('/instance-pane/a%2Fb%3Fc/')
  })

  it('is same-origin relative so it inherits the dashboard scheme and host', () => {
    expect(relayPaneUrl({ capability: 'X' }).startsWith('/instance-pane/')).toBe(true)
  })
})
