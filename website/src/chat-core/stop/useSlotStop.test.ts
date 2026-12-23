/**
 * useSlotStop's shared soft-press memo: a press kept across a remount must follow
 * the running turn it was made in, including the moment that turn gets its number.
 */
import { describe, it, expect, afterEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import type { AppDispatch, RootState } from '../../store'
import { useSlotStop, __resetSlotStopPressesForTests } from './useSlotStop'

type PaneSlot = RootState['dashboard']['slots'][number]

// A dispatch whose stop request never answers: the press stays pending.
const pending = (() => new Promise(() => {})) as unknown as AppDispatch

const slot = (turn?: number) => ({ key: 's1', running: true, ...(turn === undefined ? {} : { turn, turn_gen: 'g' }) }) as unknown as PaneSlot

afterEach(() => { __resetSlotStopPressesForTests() })

describe('useSlotStop press memo', () => {
  it('a press made before the turn was numbered is still pending after a remount once it is numbered', () => {
    const first = renderHook(() => useSlotStop({ slotKey: 's1', busy: true, paneSlot: slot(), dispatch: pending }))
    act(() => first.result.current.onStop())
    expect(first.result.current.paneStopState).toBe('soft_pending')
    first.unmount()
    const second = renderHook(() => useSlotStop({ slotKey: 's1', busy: true, paneSlot: slot(1), dispatch: pending }))
    expect(second.result.current.paneStopState).toBe('soft_pending')
  })

  it('that press does not carry into the next numbered turn', () => {
    const first = renderHook(() => useSlotStop({ slotKey: 's1', busy: true, paneSlot: slot(), dispatch: pending }))
    act(() => first.result.current.onStop())
    first.unmount()
    // The numbered turn reads the press, so it now belongs to turn 1.
    renderHook(() => useSlotStop({ slotKey: 's1', busy: true, paneSlot: slot(1), dispatch: pending })).unmount()
    const next = renderHook(() => useSlotStop({ slotKey: 's1', busy: true, paneSlot: slot(2), dispatch: pending }))
    expect(next.result.current.paneStopState).toBe('idle')
  })
})
