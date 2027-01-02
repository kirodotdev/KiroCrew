import { describe, it, expect } from 'vitest'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import { findPinnedPromptIdx, isPromptMessage } from '../utils/pinnedPrompt'
import type { ChatMessage } from '../types'

const TOKEN = 'a'.repeat(32)

// A chat that asked for a workflow, whose run then ended: the gateway wrote the
// row that reads the run's end as a user row, which no person typed.
function finishedRunChat(): ChatMessage[] {
  const out: ChatMessage[] = []
  const push = (role: string, content: string, meta?: ChatMessage['meta']) => out.push({ role, content, meta, ts: '2026-11-25T05:47:00Z' } as unknown as ChatMessage)
  push('user', 'run build-and-verify')
  push('assistant', 'The build-and-verify workflow is running.')
  push('user', `[Workflow \`build-and-verify\` completed] Kiro Agent's reply follows (observe ${TOKEN})`, { kas_marker: true })
  push('assistant', 'The run completed.')
  return out
}

describe('pinned prompt beside a Kiro Workflows turn row', () => {
  it("pins the person's own prompt, not the row that reads the run's end", () => {
    // Given: the chat scrolled past both user rows
    const items = applyRunningState(groupDisplayItems(finishedRunChat()), false)
    // When: the banner picks its prompt
    const pinIdx = findPinnedPromptIdx(items, items.length)
    // Then: it is the person's request
    const item = items[pinIdx]
    expect(item && item.kind === 'single' ? item.msg.content : null).toBe('run build-and-verify')
  })

  it('reads a reconnect row as no prompt either', () => {
    // Given: the gateway's reconnect row
    const row = (content: string, meta?: ChatMessage['meta']) => ({ role: 'user', content, meta }) as unknown as ChatMessage
    const reconnect = `Reconnect workflow runs (reconnect ${TOKEN})`
    // When / Then: it is not a prompt the person typed
    expect(isPromptMessage(row(reconnect, { kas_marker: true }))).toBe(false)
    // but the same text a person pasted, and any other text they typed, is
    expect(isPromptMessage(row(reconnect))).toBe(true)
    // and so is another sender's message of that shape, which the pin must not hide
    expect(isPromptMessage(row(reconnect, { drains_alone: true, personAuthorityWithheld: true }))).toBe(true)
    expect(isPromptMessage(row('run build-and-verify'))).toBe(true)
  })
})
