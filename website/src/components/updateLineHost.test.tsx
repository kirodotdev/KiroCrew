import { describe, expect, it } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useHostUpdateLine, useUpdateLineHosted } from './updateLineHost'

describe('updateLineHost', () => {
  it('reports a host only while one hosts the line, counting several', () => {
    const reader = renderHook(() => useUpdateLineHosted())
    expect(reader.result.current).toBe(false)

    const first = renderHook(({ on }) => useHostUpdateLine(on), { initialProps: { on: true } })
    expect(reader.result.current).toBe(true)
    const second = renderHook(() => useHostUpdateLine(true))

    // One host stops: the other still hosts the line.
    act(() => { first.rerender({ on: false }) })
    expect(reader.result.current).toBe(true)
    act(() => { second.unmount() })
    expect(reader.result.current).toBe(false)

    // A host that never turned on leaves nothing behind when it goes.
    act(() => { first.unmount() })
    expect(reader.result.current).toBe(false)
  })
})
