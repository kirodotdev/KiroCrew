/**
 * Every cross-window channel tolerates a refused `BroadcastChannel`. A relayed
 * remote pane is an opaque-origin document (CSP `sandbox` without
 * `allow-same-origin`), where the constructor throws `SecurityError`; an
 * unguarded constructor there crashes the subscribing component (chat popouts
 * on every chat pane, artifact comments on every artifact).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

beforeEach(() => {
  vi.resetModules()
  vi.stubGlobal(
    'BroadcastChannel',
    class {
      constructor() {
        throw new DOMException('opaque origin', 'SecurityError')
      }
    },
  )
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('a refused BroadcastChannel', () => {
  it('leaves popout subscriptions and posts working', async () => {
    const { createPopoutController } = await import('../utils/popoutController')
    const ctl = createPopoutController({
      channelName: 'test-popouts',
      logLabel: 'test',
      buildUrl: id => '/popout/' + id,
      windowName: id => 'popout-' + id,
      mainViewUrl: () => '/',
    })
    let cleanup: () => void = () => {}
    expect(() => { cleanup = ctl.subscribe(() => {}) }).not.toThrow()
    expect(() => ctl.focusPopout('x')).not.toThrow()
    expect(ctl.getSnapshot().size).toBe(0)
    cleanup()
  })

  it('leaves artifact comment sync working', async () => {
    const sync = await import('../utils/artifactCommentsSync')
    let cleanup: () => void = () => {}
    expect(() => { cleanup = sync.onCommentsChanged('slug', () => {}) }).not.toThrow()
    expect(() => sync.announceCommentsChanged('slug')).not.toThrow()
    cleanup()
  })

  it('opens no channel through the shared opener', async () => {
    const { openBroadcastChannel } = await import('../utils/safeBroadcastChannel')
    expect(openBroadcastChannel('any')).toBeNull()
  })
})
