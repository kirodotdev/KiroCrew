// The note chips' host (`useNoteChips`): a chip's label goes to the note route of the
// active session, and the offer is spent only once the gateway took the note.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, renderHook } from '@testing-library/react'

const postOptionNote = vi.fn()
vi.mock('../api/client', () => ({ api: { postOptionNote: (...a: unknown[]) => postOptionNote(...a) } }))

import { useNoteChips } from '../components/chat/noteChips'

describe('useNoteChips', () => {
  beforeEach(() => { postOptionNote.mockReset() })

  it("posts the label to the session's note route and spends that offer", async () => {
    postOptionNote.mockResolvedValue({ ok: true, appended: true, visibleDeferred: false })
    const { result } = renderHook(() => useNoteChips('slot-a', 'row-1'))
    expect(result.current.spent).toBe(false)
    await act(async () => { await result.current.postNote('Wait for CI') })
    expect(postOptionNote).toHaveBeenCalledWith('slot-a', 'Wait for CI')
    expect(result.current.spent).toBe(true)
  })

  it('a refused note leaves the offer standing and rejects to the chip', async () => {
    postOptionNote.mockRejectedValue(new Error('429'))
    const { result } = renderHook(() => useNoteChips('slot-a', 'row-1'))
    await act(async () => { await expect(result.current.postNote('Wait for CI')).rejects.toThrow('429') })
    expect(result.current.spent).toBe(false)
  })

  it('spends only the offer it answered: a newer row or another session offers again', async () => {
    postOptionNote.mockResolvedValue({ ok: true })
    const { result, rerender } = renderHook(({ slot, row }) => useNoteChips(slot, row), { initialProps: { slot: 'slot-a', row: 'row-1' } })
    await act(async () => { await result.current.postNote('Wait for CI') })
    rerender({ slot: 'slot-a', row: 'row-2' })
    expect(result.current.spent).toBe(false)
    rerender({ slot: 'slot-b', row: 'row-1' })
    expect(result.current.spent).toBe(false)
  })
})
