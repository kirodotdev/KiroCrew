/** A sub-agent result steered into the running turn (`meta.steer`, written by
 *  `completion_steer.py`) joins that turn: the reply being spoken goes on. A result
 *  that opens a turn of its own still starts the voice clean. */
import { describe, expect, it, vi } from 'vitest'
import { renderHook } from '@testing-library/react'
import { QueryClient } from '@tanstack/react-query'
import { store } from '../../store'
import { useChatStream } from './chatStream'
import type { StreamBuffers } from './streamBuffers'
import type { VoicePlayback } from './voicePlayback'

vi.mock('../../lib/storeFocusedSlot', () => ({ storeFocusedSlot: () => 'main' }))

function deliver(meta: Record<string, unknown>) {
  const buffers = { flushChunks: vi.fn(), bufferSlotActivity: vi.fn() } as unknown as StreamBuffers
  const resetForNewTurn = vi.fn()
  const voice = { resetForNewTurn } as unknown as VoicePlayback
  const { result } = renderHook(() => useChatStream({ dispatch: store.dispatch, queryClient: new QueryClient(), buffers, voice, reconnectingRef: { current: false } }))
  result.current.onChatMessage({ slot: 'main', role: 'subagent', content: '[Subagent completion event] a1', ts: '2026-12-29T04:00:00Z', meta })
  return resetForNewTurn
}

describe('a sub-agent result row and the voice', () => {
  it('a result steered into the running turn keeps the reply speaking', () => {
    expect(deliver({ steer: true })).not.toHaveBeenCalled()
  })

  it('a result that opens its own turn starts the voice clean', () => {
    expect(deliver({})).toHaveBeenCalledTimes(1)
  })
})
