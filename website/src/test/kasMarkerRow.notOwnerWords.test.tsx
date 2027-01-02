/**
 * The row the gateway writes to drive a Kiro Workflow is stored with role `user`, and
 * the transcript draws it as a one-line note. Nothing that looks for the person's own
 * last message takes it: the arrow-up recall, edit-last, and the pinned prompt.
 */
import { act, renderHook } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactNode } from 'react'
import { describe, expect, it, vi } from 'vitest'

vi.mock('../hooks/useChatPins', () => ({
  useChatPins: () => ({ pins: [], loading: false, error: null, clearError: vi.fn(), isPinned: () => false, pinMessage: vi.fn(), unpinMessage: vi.fn(), unpinById: vi.fn(), refresh: vi.fn() }),
}))

import type { ChatMessage } from '../types'
import { promptHistoryFromMessages } from '../components/composerPromptHistory'
import { useTranscriptPins } from '../pages/chat/page/transcriptPins'
import { isPromptMessage } from '../utils/pinnedPrompt'

const row = (ts: string, content: string, meta: Record<string, unknown> = {}) =>
  ({ role: 'user', content, ts, cls: '', meta: { mid: `m-${ts}`, ...meta } }) as unknown as ChatMessage
const OBSERVE = `[Workflow \`deploy\` completed] Kiro Agent's reply follows (observe ${'a'.repeat(32)})`
const messages = [row('t1', 'deploy it'), row('t2', OBSERVE, { kas_marker: true })]

describe("a workflow's marker row is not the person's last message", () => {
  it('arrow-up recall and the pinned prompt pass over it, and keep a person who pasted the same text', () => {
    expect(promptHistoryFromMessages(messages).map(p => p.text)).toEqual(['deploy it'])
    expect(messages.map(isPromptMessage)).toEqual([true, false])
    expect(isPromptMessage(row('t3', OBSERVE))).toBe(true)
  })

  it('edit-last opens the message the person sent', () => {
    const items = messages.map((msg, idx) => ({ kind: 'single', msg, idx }))
    const p = {
      dispatch: vi.fn(), activeSlot: 'slot-a', messages, messagesRef: { current: messages }, cursorIsForActiveSlot: true, scrollerRef: { current: null },
      search: { isOpen: false }, navToMessage: vi.fn(() => true), setEditLast: vi.fn(), editSeqRef: { current: 0 }, renderedDisplayItems: items,
      renderedTranscript: { messages, displayItems: items }, rowOfMessage: (m: ChatMessage) => messages.indexOf(m),
    } as unknown as Parameters<typeof useTranscriptPins>[0]
    const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={client}>{children}</QueryClientProvider>
    const { result } = renderHook(() => useTranscriptPins(p), { wrapper })
    act(() => { result.current.handleEditLastRequest() })
    expect(p.setEditLast).toHaveBeenCalledWith(expect.objectContaining({ ts: 't1', index: 0 }))
  })
})
