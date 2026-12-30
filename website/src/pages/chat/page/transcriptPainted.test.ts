/** A read that only decorates a chat's rows waits until they were painted. */
import { act, renderHook } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { useTranscriptPainted } from './transcriptPainted'

let frames: Array<() => void> = []
/** The browser draws one frame. */
const paint = () => act(() => {
  const due = frames
  frames = []
  for (const frame of due) frame()
  vi.runAllTimers()
})

beforeEach(() => {
  frames = []
  vi.useFakeTimers()
  vi.stubGlobal('requestAnimationFrame', (cb: () => void) => frames.push(cb))
  vi.stubGlobal('cancelAnimationFrame', (id: number) => { frames[id - 1] = () => {} })
})
afterEach(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

const mount = (slot: string | null, shown: boolean) =>
  renderHook(({ slot, shown }: { slot: string | null; shown: boolean }) => useTranscriptPainted(slot, shown), { initialProps: { slot, shown } })

describe('useTranscriptPainted', () => {
  it('turns true with the frame that drew the rows, not before', () => {
    const { result, rerender } = mount('chat-1', false)
    paint()
    expect(result.current).toBe(false)
    rerender({ slot: 'chat-1', shown: true })
    expect(result.current).toBe(false)
    paint()
    expect(result.current).toBe(true)
  })

  it('stays true while the rows stream, and starts over for another chat', () => {
    const { result, rerender } = mount('chat-1', true)
    paint()
    rerender({ slot: 'chat-1', shown: false })
    expect(result.current).toBe(true)

    rerender({ slot: 'chat-2', shown: false })
    paint()
    expect(result.current).toBe(false)
    rerender({ slot: 'chat-2', shown: true })
    paint()
    expect(result.current).toBe(true)
  })

  it('a chat left before its frame does not count for the next one', () => {
    const { result, rerender } = mount('chat-1', true)
    rerender({ slot: 'chat-2', shown: false })
    paint()
    expect(result.current).toBe(false)
  })
})
