/**
 * The close request the locked rail toggle sends (hooks/useSessionsListOnScreen.ts):
 * a no-op with no chat page mounted, and gone once the registering page unmounts.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { useEffect } from 'react'
import { act, cleanup, render, renderHook } from '@testing-library/react'
import { registerSessionsListClose, requestSessionsListClose, useSessionsListClosable, __resetSessionsListOnScreen } from '../hooks/useSessionsListOnScreen'

afterEach(() => { cleanup(); __resetSessionsListOnScreen() })

function Page({ close }: { close: () => void }) {
  useEffect(() => registerSessionsListClose(close), [close])
  return null
}

describe('requestSessionsListClose', () => {
  it('is a no-op that answers false with no chat page mounted', () => {
    expect(requestSessionsListClose()).toBe(false)
  })

  it('calls the mounted page\'s close, and stops once that page unmounts', () => {
    const close = vi.fn(() => true)
    const { unmount } = render(<Page close={close} />)
    expect(requestSessionsListClose()).toBe(true)
    expect(close).toHaveBeenCalledTimes(1)
    unmount()
    expect(requestSessionsListClose()).toBe(false)
    expect(close).toHaveBeenCalledTimes(1)
  })

  it('reports closable only while a page has a close registered', () => {
    const { result } = renderHook(() => useSessionsListClosable())
    expect(result.current).toBe(false)
    let unregister = () => {}
    act(() => { unregister = registerSessionsListClose(() => true) })
    expect(result.current).toBe(true)
    act(() => unregister())
    expect(result.current).toBe(false)
  })

  it('answers false when the page cannot take the list off screen (the no-sessions force-open)', () => {
    render(<Page close={() => false} />)
    expect(requestSessionsListClose()).toBe(false)
  })
})
