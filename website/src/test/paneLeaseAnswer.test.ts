import { describe, it, expect, vi, afterEach } from 'vitest'
import { installPaneLeaseAnswer } from '../lib/paneLeaseAnswer'

const HUB = 'http://127.0.0.1:7777'
let uninstall: (() => void) | null = null
afterEach(() => { uninstall?.(); uninstall = null; vi.restoreAllMocks() })

const fromParent = (data: unknown, source: unknown = window.parent) => window.dispatchEvent(
  new MessageEvent('message', { source: source as MessageEventSource, origin: HUB, data }))

describe('installPaneLeaseAnswer', () => {
  it('answers a lease ping synchronously with the same nonce, with no component mounted', () => {
    // Installed from main.tsx for the document's lifetime: the answer must not
    // depend on EmbeddedHostBridge being mounted, nor wait for a frame.
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    uninstall = installPaneLeaseAnswer()
    fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 'n-7' })
    expect(post).toHaveBeenCalledTimes(1)
    expect(post).toHaveBeenCalledWith({ type: 'mc-embedded-alive', v: 1, nonce: 'n-7' }, HUB)
  })

  it('answers only the direct parent, and only a well-formed nonce', () => {
    const post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
    uninstall = installPaneLeaseAnswer()
    fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 'n-8' }, null)
    fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 7 })
    fromParent({ type: 'mc-embedded-ping', v: 1, nonce: 'x'.repeat(65) })
    expect(post).not.toHaveBeenCalled()
  })
})
