import { act, renderHook } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { GraphNodeRow } from '../api/client/memory'
import { NAMING_LANES, useClickFocus } from '../pages/overview/memoryGraph/useClickFocus'
import type { ClickFocus } from '../pages/overview/memoryGraph/clickFocus'

const row = (id: string, label = '', links: [string, number][] = []) => ({ id, label, links, kind: 'fact' }) as unknown as GraphNodeRow

describe('the card list\'s title reads for unnamed neighbours', () => {
  it('reads NAMING_LANES at a time and moves on past reads that bring nothing', () => {
    const ids = Array.from({ length: 9 }, (_, i) => `n${i}`)
    const rows = new Map<string, GraphNodeRow>([['hub', row('hub', 'hub', ids.map((id, i) => [id, 0.9 - i * 0.01] as [string, number]))], ...ids.map(id => [id, row(id)] as [string, GraphNodeRow])])
    const asked: string[] = [], pending: (() => void)[] = []
    const focus = { current: null as ClickFocus | null }
    const { result } = renderHook(() => useClickFocus({
      openedId: 'hub', dim: true, rowOf: id => rows.get(id), focus, repaint: () => {}, grow: () => {},
      nameDot: (r, _named, ended) => { asked.push(r.id); pending.push(ended) },
    }))
    expect(asked).toEqual(ids.slice(0, NAMING_LANES))
    // Every read ends with no title (a failure, a gone memory): the next ones are asked anyway.
    while (pending.length) act(() => { pending.shift()!() })
    expect(asked).toEqual(ids)
    expect(result.current.rows).toEqual([])
    expect(focus.current?.kept.size).toBe(10)
  })
})

describe('the growth of the opened memory\'s lines', () => {
  it('starts on the open, again when its links are read after it, and ends on the close', () => {
    const calls: boolean[] = []
    const rows = new Map<string, GraphNodeRow>([['a', row('a', 'a')], ['b', row('b', 'b')]])
    const focus = { current: null as ClickFocus | null }
    const { rerender } = renderHook(({ openedId }: { openedId: string | null }) => useClickFocus({
      openedId, dim: true, rowOf: id => rows.get(id), focus, repaint: () => {}, nameDot: () => {}, grow: open => { calls.push(open) },
    }), { initialProps: { openedId: 'a' as string | null } })
    expect(calls).toEqual([true])
    // A re-render with nothing new does not restart it.
    rerender({ openedId: 'a' })
    expect(calls).toEqual([true])
    // The opened row's links arrive after the open (a view read them): they grow then, not appear whole.
    rows.set('a', row('a', 'a', [['b', 0.9]]))
    rerender({ openedId: 'a' })
    expect(calls).toEqual([true, true])
    rerender({ openedId: null })
    expect(calls).toEqual([true, true, false])
  })
})

