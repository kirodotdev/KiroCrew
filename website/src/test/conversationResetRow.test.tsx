import { describe, expect, it } from 'vitest'
import { defaultMessageRenderers } from '../app-sdk/messageRenderers'
import { createTranscriptRenderers } from '../pages/chat/transcriptRenderers'
import type { ChatMessage } from '../types'

const resetRow: ChatMessage = { role: 'notice', content: '', cls: '', meta: { kind: 'conversation_reset' } }

describe('conversation reset row', () => {
  it('draws nothing in the chat transcript or an embed', () => {
    const lists = [defaultMessageRenderers, createTranscriptRenderers({} as never)]
    for (const list of lists) {
      const renderer = list.find(item => item.id === 'conversation_reset')!
      expect(renderer.match?.(resetRow)).toBe(true)
      expect(renderer.render(resetRow, {} as never)).toBeNull()
    }
  })
})
