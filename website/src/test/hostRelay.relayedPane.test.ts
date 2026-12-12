/**
 * A RELAYED pane (loaded under `/instance-pane/<capability>/` in the relay's opaque
 * sandbox) is framed by the hub on its own tunnel origin, which is not loopback. The
 * embedded switcher posts up to the hub through `postToHost`, which only sends to a
 * recorded host origin; the loopback-only rule would clear the hub's origin and every
 * switch / pin relay would silently send nothing. Relay mode accepts the hub's bare
 * tuple origin; the direct-pane loopback contract is unchanged (hostRelay.test.ts).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))
vi.mock('../lib/basePath', () => ({ isRelayedPane: vi.fn(() => true) }))
import { isRelayedPane } from '../lib/basePath'
import { noteHostOrigin, postToHost } from '../lib/hostRelay'

const PAYLOAD = { type: 'mc-switch-instance', v: 1, id: null }

describe('postToHost in a relayed pane', () => {
  let post: ReturnType<typeof vi.spyOn>
  beforeEach(() => {
    vi.mocked(isRelayedPane).mockReturnValue(true)
    post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
  })
  afterEach(() => {
    noteHostOrigin(null)
    post.mockRestore()
  })

  it('posts to the hub tunnel origin it received the model from', () => {
    noteHostOrigin('https://hub.example')
    expect(postToHost(PAYLOAD)).toBe(true)
    expect(post).toHaveBeenCalledWith(PAYLOAD, 'https://hub.example')
  })

  it('still refuses a value that is not a bare tuple origin', () => {
    for (const bad of ['null', '', 'https://hub.example/path', 'javascript:alert(1)', 'not a url']) {
      noteHostOrigin(bad)
      expect(postToHost(PAYLOAD), bad).toBe(false)
    }
    expect(post).not.toHaveBeenCalled()
  })
})

describe('postToHost in a direct (non-relayed) pane', () => {
  let post: ReturnType<typeof vi.spyOn>
  beforeEach(() => {
    vi.mocked(isRelayedPane).mockReturnValue(false)
    post = vi.spyOn(window.parent, 'postMessage').mockImplementation(() => {})
  })
  afterEach(() => {
    noteHostOrigin(null)
    post.mockRestore()
  })

  it('keeps refusing a non-loopback parent (the loopback contract is unchanged)', () => {
    noteHostOrigin('https://hub.example')
    expect(postToHost(PAYLOAD)).toBe(false)
    expect(post).not.toHaveBeenCalled()
  })

  it('still accepts a loopback parent', () => {
    noteHostOrigin('http://127.0.0.1:7777')
    expect(postToHost(PAYLOAD)).toBe(true)
  })
})
