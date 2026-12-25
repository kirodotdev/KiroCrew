/** "Unread, then newest" holds: the opened chat keeps its unread place while it is
 *  open, and nothing re-sorts while the list is hovered or pressed. */
import { describe, it, expect } from 'vitest'
import { renderHook } from '@testing-library/react'
import { useUnreadFirst } from './unreadSort'

type Props = { unread: ReadonlySet<string>; openKey: string | null; frozen: boolean }
const sorted = (s: ReadonlySet<string>) => [...s].sort()

function mount(initial: Props) {
  return renderHook((p: Props) => useUnreadFirst(p), { initialProps: initial })
}

describe('useUnreadFirst', () => {
  it('passes the unread set through when nothing is open or held', () => {
    const unread = new Set(['a', 'b'])
    const { result } = mount({ unread, openKey: null, frozen: false })
    expect(result.current).toBe(unread)
  })

  it('keeps the opened chat in the unread part until another chat opens', () => {
    const { result, rerender } = mount({ unread: new Set(['a', 'b']), openKey: null, frozen: false })
    // Opening `a` and marking it read land in the same render.
    rerender({ unread: new Set(['b']), openKey: 'a', frozen: false })
    expect(sorted(result.current)).toEqual(['a', 'b'])
    // A later unread change elsewhere keeps the hold.
    rerender({ unread: new Set(['b', 'c']), openKey: 'a', frozen: false })
    expect(sorted(result.current)).toEqual(['a', 'b', 'c'])
    // Opening `c` lets `a` go and holds `c` the same way.
    rerender({ unread: new Set(['b']), openKey: 'c', frozen: false })
    expect(sorted(result.current)).toEqual(['b', 'c'])
    // Opening a read chat holds nothing.
    rerender({ unread: new Set(['b']), openKey: 'd', frozen: false })
    expect(sorted(result.current)).toEqual(['b'])
  })

  it('holds the open chat when it is marked read a render after it opened', () => {
    const { result, rerender } = mount({ unread: new Set(['a']), openKey: null, frozen: false })
    rerender({ unread: new Set(['a']), openKey: 'a', frozen: false })
    rerender({ unread: new Set(), openKey: 'a', frozen: false })
    expect(sorted(result.current)).toEqual(['a'])
  })

  it('does not hold a chat that was already read when it opened', () => {
    const { result, rerender } = mount({ unread: new Set(['b']), openKey: null, frozen: false })
    rerender({ unread: new Set(['b']), openKey: 'a', frozen: false })
    expect(sorted(result.current)).toEqual(['b'])
  })

  it('keeps the drawn set while frozen and picks up the live one after', () => {
    const { result, rerender } = mount({ unread: new Set(['a']), openKey: null, frozen: false })
    rerender({ unread: new Set(['a']), openKey: null, frozen: true })
    // A background chat turns unread under the pointer: no re-sort.
    rerender({ unread: new Set(['a', 'z']), openKey: null, frozen: true })
    expect(sorted(result.current)).toEqual(['a'])
    rerender({ unread: new Set(['a', 'z']), openKey: null, frozen: false })
    expect(sorted(result.current)).toEqual(['a', 'z'])
  })

  it('lets a held chat settle on switching while the pointer is away, but not under it', () => {
    const { result, rerender } = mount({ unread: new Set(['a']), openKey: null, frozen: false })
    rerender({ unread: new Set(), openKey: 'a', frozen: false })
    // Clicking another chat with the pointer on the list: `a` stays until it leaves.
    rerender({ unread: new Set(), openKey: 'b', frozen: true })
    expect(sorted(result.current)).toEqual(['a'])
    rerender({ unread: new Set(), openKey: 'b', frozen: false })
    expect(sorted(result.current)).toEqual([])
  })
})
