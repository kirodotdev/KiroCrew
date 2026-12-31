/**
 * An Undo pressed while an embedded pane is offline keeps its offer: the move
 * it would replay is refused offline, so consuming the offer would leave the
 * item moved with nothing to press once the pane is back.
 */
import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'

vi.mock('../lib/embedded', () => ({ isEmbeddedPane: vi.fn(() => true) }))

import useMoveUndo from '../hooks/useMoveUndo'
import { notePaneOffline } from '../lib/paneOffline'

afterEach(() => { notePaneOffline(false) })

describe('move Undo offline', () => {
  it('keeps the offer when Undo is pressed offline, and undoes once back', () => {
    let at: string | null = 'work'
    const apply = vi.fn((_key: string, folder: string | null, opts?: { onCommitted?: () => void }) => {
      at = folder
      opts?.onCommitted?.()
    })
    const deps = { locate: () => at, apply, folderExists: () => true }
    const { result } = renderHook(() => useMoveUndo(deps))
    at = null
    act(() => { result.current.arm({ itemKey: 'chat-1', fromFolderId: null, toFolderId: 'work', toFolderName: 'Work' }) })
    const offer = result.current.offer!
    expect(offer.live).toBe(true)
    notePaneOffline(true)
    act(() => { result.current.undo(offer.id) })
    expect(apply).toHaveBeenCalledTimes(1)
    expect(result.current.offer?.id).toBe(offer.id)
    notePaneOffline(false)
    act(() => { result.current.undo(offer.id) })
    expect(apply).toHaveBeenLastCalledWith('chat-1', null)
    expect(result.current.offer).toBeNull()
  })
})
