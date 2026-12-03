import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { hideRelayCrew, setHiddenRelayCrews, unhideRelayCrews, useHiddenRelayCrews } from './hiddenRelayCrews'

const KEY = 'mc-relay-crews-hidden'
const stored = () => JSON.parse(localStorage.getItem(KEY) ?? '[]')

beforeEach(() => {
  localStorage.clear()
  setHiddenRelayCrews([])
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('hiddenRelayCrews', () => {
  it.each(['reads', 'writes', 'reads and writes'])('keeps local hides and selective unhide when storage fails on %s', (failure) => {
    const { result } = renderHook(() => useHiddenRelayCrews())
    const denied = () => { throw new DOMException('Storage denied', 'SecurityError') }
    if (failure.includes('reads')) vi.spyOn(Storage.prototype, 'getItem').mockImplementation(denied)
    if (failure.includes('writes')) vi.spyOn(Storage.prototype, 'setItem').mockImplementation(denied)
    vi.spyOn(console, 'warn').mockImplementation(() => {})

    act(() => hideRelayCrew('ep-a'))
    act(() => hideRelayCrew('ep-b'))
    expect([...result.current]).toEqual(['ep-a', 'ep-b'])
    act(() => unhideRelayCrews(['ep-a']))
    expect([...result.current]).toEqual(['ep-b'])

    vi.restoreAllMocks()
    act(() => hideRelayCrew('ep-c'))
    expect(stored()).toEqual(['ep-b', 'ep-c'])
    // After persistence recovers, merge another window's choice again.
    localStorage.setItem(KEY, JSON.stringify(['ep-b', 'ep-c', 'ep-d']))
    act(() => unhideRelayCrews(['ep-c']))
    expect(stored()).toEqual(['ep-b', 'ep-d'])
  })
  it("keeps another window's hide when this one hides a Crew, and shows it at once", () => {
    const { result } = renderHook(() => useHiddenRelayCrews())
    // Another window of the same browser hid ep-a since this one last wrote.
    act(() => {
      localStorage.setItem(KEY, JSON.stringify(['ep-a']))
      window.dispatchEvent(new StorageEvent('storage', { key: KEY }))
    })
    expect([...result.current]).toEqual(['ep-a'])
    // A write that lands before the event is merged too.
    localStorage.setItem(KEY, JSON.stringify(['ep-a', 'ep-c']))
    act(() => hideRelayCrew('ep-b'))
    expect(stored()).toEqual(['ep-a', 'ep-c', 'ep-b'])
    expect([...result.current]).toEqual(['ep-a', 'ep-c', 'ep-b'])
  })

  it('shows again only the Crews it is given', () => {
    setHiddenRelayCrews(['ep-a', 'ep-b', 'ep-c'])
    unhideRelayCrews(['ep-a', 'ep-c'])
    expect(stored()).toEqual(['ep-b'])
  })

  it('reads a corrupted value as nothing hidden', () => {
    localStorage.setItem(KEY, '{not json')
    hideRelayCrew('ep-a')
    expect(stored()).toEqual(['ep-a'])
  })
})
