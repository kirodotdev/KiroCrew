/**
 * A send with a picked knowledge block that waits in the queue and then runs.
 *
 * The queue entry keeps only the envelope mark (`meta.knowledgeEnvelope`, from
 * `knowledge_meta` in the gateway), and the drain writes that entry meta on the
 * row it persists. The row's text still opens with the injected
 * `[KNOWLEDGE CONTEXT ...]` block, and the row has no `meta.knowledge`. So the
 * person's bubble must hide it from the mark the queued row carries, live
 * (queue_pop) and after a reload.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render } from '@testing-library/react'
import reducer, { appendQueuedMessage, removeQueuedMessage } from '../store/chatSlice'
import { renderUserContent } from '../pages/chat/ChatPageMessageContent'
import { expandKnowledgeBlock, type KnowledgeBlock } from '../pages/chat/useKnowledgeFetch'
import { knowledgeEnvelopeMark } from '../utils/knowledgeEnvelope'
import { buildOutgoingTurn } from '../chat-core/composer/outgoingTurn'
import { formatToken, type PasteBlock } from '../utils/pasteTokens'
import { quoteBlock, stripQuoteBlock } from '../chat-core/composer/messageQuote'

const block: KnowledgeBlock = {
  items: [{ id: 'k1', title: 'zzq-doc', source: 'zzq-src', match_type: 'kw', tokens: 5, summary: '', content: 'zzq-secret-kb-text' }],
  totalTokens: 5,
}
const mark = knowledgeEnvelopeMark(expandKnowledgeBlock(block))
const slot = 'kb-slot'
const ts = '2026-12-06T10:00:00Z'
const wire = expandKnowledgeBlock(block) + '\nzzq typed body'

/** The row `queue_pop` rebuilds for a queued send: the card's meta is what the
 *  `queue_push` frame carried (`queue_entry_view`), the pop frame carries the
 *  send id (`queue_drain.py` `_pop_meta`). */
function poppedRow(content: string, entryMeta: Record<string, unknown>) {
  let state = reducer(undefined, { type: '@@INIT' })
  state = reducer(state, appendQueuedMessage({ slot, content, ts, queue_id: 'q1', meta: { ...entryMeta, sendId: 's1' } }))
  state = reducer(state, removeQueuedMessage({ slot, content, queue_id: 'q1', meta: { sendId: 's1' } }))
  const row = (state.slotMessages[slot] ?? []).find(m => m.role === 'user')
  expect(row).toBeDefined()
  return row!
}

describe('a queued send with knowledge, once it runs', () => {
  beforeEach(() => { vi.useFakeTimers(); vi.setSystemTime(new Date(ts)) })
  afterEach(() => { vi.useRealTimers() })

  it('live row from queue_pop: the bubble draws the typed body, never the block', () => {
    const row = poppedRow(wire, { knowledgeEnvelope: mark })
    const { container } = render(<>{renderUserContent({ content: row.content, meta: row.meta })}</>)
    expect(container).toHaveTextContent('zzq typed body')
    expect(container.textContent).not.toContain('KNOWLEDGE CONTEXT')
    expect(container.textContent).not.toContain('zzq-secret-kb-text')
  })

  it('persisted row after a reload: the drain wrote the entry meta (the mark, no meta.knowledge)', () => {
    const { container } = render(<>{renderUserContent({ content: wire, meta: { knowledgeEnvelope: mark, sendId: 's1' } })}</>)
    expect(container).toHaveTextContent('zzq typed body')
    expect(container.textContent).not.toContain('KNOWLEDGE CONTEXT')
    expect(container.textContent).not.toContain('zzq-secret-kb-text')
  })

  it('with a quote: the block under the quote card is hidden too', () => {
    const quote = { role: 'assistant' as const, text: 'zzq quoted reply' }
    const content = quoteBlock(quote) + '\n\n' + wire
    const body = stripQuoteBlock(content, quote)
    const { container } = render(<>{renderUserContent({ content: body, meta: { knowledgeEnvelope: mark, quote, sendId: 's1' } })}</>)
    expect(container).toHaveTextContent('zzq typed body')
    expect(container.textContent).not.toContain('zzq-secret-kb-text')
  })

  it('a mark that does not match the text hides nothing (text the person typed stays)', () => {
    const typed = 'hi\n' + wire
    const { container } = render(<>{renderUserContent({ content: typed, meta: { knowledgeEnvelope: mark, sendId: 's1' } })}</>)
    expect(container.textContent).toContain('KNOWLEDGE CONTEXT')
  })

  it('with a pasted block: the chip is drawn and the knowledge block stays hidden', () => {
    const paste: PasteBlock = { id: 'p1', seq: 1, content: 'zzq-paste-1\nzzq-paste-2\nzzq-paste-3', lines: 3 }
    const turn = buildOutgoingTurn({ text: 'zzq typed body ' + formatToken(paste), pastes: [paste], knowledge: block }, 'send')
    // The persisted row: the drain wrote the entry's mark and paste blocks (`merged_pastes`).
    const meta = { knowledgeEnvelope: mark, pastes: [paste], sendId: 's1' }
    const { container, getAllByRole } = render(<>{renderUserContent({ content: turn.wire.trimEnd(), meta })}</>)
    expect(container.textContent).not.toContain('KNOWLEDGE CONTEXT')
    expect(container).toHaveTextContent('zzq typed body')
    expect(getAllByRole('button', { name: 'Expand pasted 3 lines' })).toHaveLength(1)
  })
})
