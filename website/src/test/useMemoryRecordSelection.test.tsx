import { describe, it, expect } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useMemoryRecordSelection } from '../pages/overview/useMemoryRecordEdit'
import type { MemoryRecord } from '../types/memoryEditing'

const ROW = { kind: 'fact', id: 'fact.1', key: 'fact.1', value_json: '"x"', text: '', source: 'user_explicit', updated_at: '2026-11-20T10:00:00Z', created_at: '2026-11-01T10:00:00Z', revision: 'a'.repeat(64) } as MemoryRecord

/** The list clears its picks whenever its query changes, a confidence settle included. */
describe('clearing a memory selection', () => {
  it('renders nothing when nothing is picked', () => {
    let renders = 0
    const { result } = renderHook(() => { renders++; return useMemoryRecordSelection() })
    const before = renders
    act(() => { result.current.clear() })
    expect(renders).toBe(before)
  })

  it('drops the rows that are picked', () => {
    const { result } = renderHook(() => useMemoryRecordSelection())
    act(() => { result.current.toggle(ROW) })
    expect(result.current.count).toBe(1)
    act(() => { result.current.clear() })
    expect(result.current.count).toBe(0)
    expect(result.current.isSelected(ROW)).toBe(false)
  })
})
