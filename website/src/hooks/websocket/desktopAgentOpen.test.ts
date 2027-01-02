/**
 * The `desktop_agent_open` frame as the dashboard reads it: only a whole
 * request reaches a listener, and a frame with no listener does nothing.
 */
import { describe, expect, it, vi } from 'vitest'
import { handleDesktopAgentOpenFrame, listenDesktopAgentOpen, readDesktopAgentOpen } from './desktopAgentOpen'

const FRAME = { id: 'open-1', route: '/chat?sid=fix-login', expires_at: 5000 }
const REQUEST = { id: 'open-1', route: '/chat?sid=fix-login', expiresAt: 5000 }

describe('readDesktopAgentOpen', () => {
  it('reads the id, route and end and nothing else', () => {
    expect(readDesktopAgentOpen({ ...FRAME, extra: 1 })).toEqual(REQUEST)
  })

  it('reads a routine that starts, which has no route', () => {
    expect(readDesktopAgentOpen({ id: 'run-1', run: true, expires_at: 5000 })).toEqual({ id: 'run-1', route: '', expiresAt: 5000, run: true })
    expect(readDesktopAgentOpen({ id: 'run-1', run: 'yes', expires_at: 5000 })).toBeNull()
  })

  it('drops a frame with a missing or wrong field', () => {
    expect(readDesktopAgentOpen(null)).toBeNull()
    expect(readDesktopAgentOpen('open')).toBeNull()
    expect(readDesktopAgentOpen({ ...FRAME, id: '' })).toBeNull()
    expect(readDesktopAgentOpen({ ...FRAME, id: 7 })).toBeNull()
    expect(readDesktopAgentOpen({ ...FRAME, route: '' })).toBeNull()
    expect(readDesktopAgentOpen({ ...FRAME, expires_at: undefined })).toBeNull()
  })
})

describe('handleDesktopAgentOpenFrame', () => {
  it('hands a whole request to each listener until it unsubscribes', () => {
    const heard = vi.fn()
    const stop = listenDesktopAgentOpen(heard)
    handleDesktopAgentOpenFrame(FRAME)
    handleDesktopAgentOpenFrame({ ...FRAME, route: 7 })
    stop()
    handleDesktopAgentOpenFrame(FRAME)
    expect(heard).toHaveBeenCalledTimes(1)
    expect(heard).toHaveBeenCalledWith(REQUEST)
  })

  it('does nothing without a listener', () => {
    expect(() => handleDesktopAgentOpenFrame(FRAME)).not.toThrow()
  })
})
