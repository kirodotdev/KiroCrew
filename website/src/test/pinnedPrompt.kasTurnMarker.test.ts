import { describe, it, expect } from 'vitest'
import { groupDisplayItems, applyRunningState } from '../pages/chat/groupDisplayItems'
import { findPinnedPromptIdx, isPromptMessage } from '../utils/pinnedPrompt'
import type { ChatMessage } from '../types'

const TOKEN = 'a'.repeat(32)

// A chat that asked for a workflow, whose run then ended: the gateway wrote the
// row that reads the run's end as a user row, which no person typed.
function finishedRunChat(): ChatMessage[] {
  const out: ChatMessage[] = []
  const push = (role: string, content: string) => out.push({ role, content, ts: '2026-11-25T05:47:00Z' } as unknown as ChatMessage)
  push('user', 'run build-and-verify')
  push('assistant', 'The build-and-verify workflow is running.')
  push('user', `[Workflow \`build-and-verify\` completed] Kiro Agent's reply follows (observe ${TOKEN})`)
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

  it('reads a launch and a reconnect row as no prompt either', () => {
    // Given: the gateway's launch and reconnect rows
    const row = (content: string) => ({ role: 'user', content }) as unknown as ChatMessage
    // When / Then: neither is a prompt the person typed
    expect(isPromptMessage(row(`Start workflow \`triage\` in \`/repo\` (launch ${TOKEN})`))).toBe(false)
    expect(isPromptMessage(row(`Reconnect workflow runs (reconnect ${TOKEN})`))).toBe(false)
    expect(isPromptMessage(row('run build-and-verify'))).toBe(true)
  })
})
