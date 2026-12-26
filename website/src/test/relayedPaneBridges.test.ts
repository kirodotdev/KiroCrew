/**
 * Every pane-to-host bridge of a RELAYED pane (RFC rfc-remote-crew-pane-relay)
 * posts to the hub origin the hub's own model came from: the relay sends
 * `Referrer-Policy: no-referrer` and the hub is not on loopback, so the direct
 * pane's referrer and loopback checks would send nothing.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

const HUB = 'https://hub.example'

async function relayedModules() {
  vi.resetModules()
  vi.doMock('../lib/basePath', async importOriginal => ({
    ...(await importOriginal<typeof import('../lib/basePath')>()),
    isRelayedPane: () => true,
  }))
  vi.doMock('../lib/embedded', () => ({ isEmbeddedPane: () => true }))
  return {
    host: await import('../lib/hostRelay'),
    notify: await import('../lib/nativeNotify'),
    unread: await import('../store/dashboard/unread'),
    clipboard: await import('../lib/paneClipboardRelay'),
  }
}

let m: Awaited<ReturnType<typeof relayedModules>>

beforeEach(async () => {
  m = await relayedModules()
})

afterEach(() => {
  vi.doUnmock('../lib/basePath')
  vi.doUnmock('../lib/embedded')
})

describe('a relayed pane bridges to its hub', () => {
  it('sends nothing before the hub has spoken', () => {
    expect(m.notify.relayTargetOrigin()).toBeNull()
  })

  it('targets the hub origin the host model came from', () => {
    m.host.noteHostOrigin(HUB)
    expect(m.notify.relayTargetOrigin()).toBe(HUB)
  })

  it('refuses an origin with a path as the hub', () => {
    m.host.noteHostOrigin('https://hub.example/x')
    expect(m.notify.relayTargetOrigin()).toBeNull()
  })

  it('posts the unread count to the hub with no referrer', () => {
    m.host.noteHostOrigin(HUB)
    const post = vi.fn()
    const spy = vi.spyOn(window, 'parent', 'get').mockReturnValue({ postMessage: post } as unknown as Window)
    try {
      m.unread._relayUnreadToParent(JSON.stringify(['a', 'b']))
    } finally {
      spy.mockRestore()
    }
    expect(post).toHaveBeenCalledWith({ source: 'kirocrew', type: 'mc-unread-slots', count: 2 }, HUB)
  })

  it('routes image copies through the hub on its tunnel origin', () => {
    m.clipboard.noteClipboardRelayHost(HUB, true)
    expect(m.clipboard.clipboardRelayAvailable()).toBe(true)
    m.clipboard.noteClipboardRelayHost('https://hub.example/x', true)
    expect(m.clipboard.clipboardRelayAvailable()).toBe(false)
  })
})
