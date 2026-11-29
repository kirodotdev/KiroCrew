import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, screen, waitFor } from '@testing-library/react'
import type { RootState } from '../store'
import { renderWithProviders, createTestStore } from './helpers'
import dashboardReducer from '../store/dashboardSlice'
import chatReducer from '../store/chatSlice'
import { clearSideChatDrafts } from '../chat-core/composer/sideChatDrafts'

/* Quote on selected Side Chat reply text works as in the main chat, but on
 * this panel's own composer: the quote lands in the SIDE composer, unsent, with
 * the caret there, and its hint does not claim the reply goes to the main chat. */

vi.mock('../components/MarkdownRenderer', () => ({
  default: ({ content }: { content: string }) => <div data-testid="md">{content}</div>,
}))
vi.mock('../components/FlyingQuote', () => ({
  default: ({ text }: { text: string }) => <div data-testid="flying-quote">{text}</div>,
}))
vi.mock('../api/client', () => ({
  api: new Proxy({} as Record<PropertyKey, unknown>, {
    get: (_t, prop) => {
      if (Object.prototype.hasOwnProperty.call(_t, prop)) return _t[prop]
      const fn = vi.fn().mockResolvedValue({})
      Object.defineProperty(_t, prop, { value: fn, writable: true, configurable: true })
      return fn
    },
  }),
  SEARCH_MIN_CHARS: 2,
}))

import SideChat from '../pages/chat/SideChat'
import { api } from '../api/client'

const SLOT = 'quote-slot'
const REPLY = 'The notes live in the archive folder.'

function storeWithReply() {
  const chat = chatReducer(undefined, { type: '@@INIT' })
  return createTestStore({
    dashboard: { ...dashboardReducer(undefined, { type: '@@INIT' }), connected: true },
    chat: {
      ...chat,
      activeSlot: SLOT,
      slotHistory: [SLOT],
      activityOpen: true,
      activityTab: 'side',
      slotSide: {
        [SLOT]: {
          messages: [
            { role: 'user', content: 'where are the notes?', ts: '2026-11-28T10:00:00Z', run_id: 'r1' },
            { role: 'assistant', content: REPLY, ts: '2026-11-28T10:00:01Z', run_id: 'r1' },
          ],
          lastRunId: 'r1',
        },
      },
    } as unknown as RootState['chat'],
  })
}

describe('SideChat selection Quote', () => {
  let addedRangeRect = false
  beforeEach(() => {
    if (!Range.prototype.getBoundingClientRect) {
      Range.prototype.getBoundingClientRect = () => new DOMRect(10, 10, 100, 20)
      addedRangeRect = true
    }
  })
  afterEach(() => {
    window.getSelection()?.removeAllRanges()
    vi.useRealTimers()
    if (addedRangeRect) {
      delete (Range.prototype as Partial<Range>).getBoundingClientRect
      addedRangeRect = false
    }
    clearSideChatDrafts()
  })

  it('offers Quote on selected side-reply text and puts the quote in the Side Chat composer, unsent', async () => {
    await act(async () => { renderWithProviders(<SideChat slot={SLOT} />, { store: storeWithReply() }) })
    const reply = await screen.findByText(REPLY)

    vi.useFakeTimers()
    const text = reply.firstChild as Text
    const range = document.createRange()
    range.setStart(text, REPLY.indexOf('archive'))
    range.setEnd(text, REPLY.indexOf('archive') + 'archive'.length)
    window.getSelection()!.removeAllRanges()
    window.getSelection()!.addRange(range)
    act(() => { reply.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, clientX: 40, clientY: 30 })) })
    act(() => { vi.advanceTimersByTime(60) })

    const quote = screen.getByRole('button', { name: 'Quote' })
    expect(quote).toHaveAccessibleDescription('Quotes the selection into the Side Chat composer — your question stays out of the main chat')
    // Ask would seed the panel the reader is already in.
    expect(screen.queryByRole('button', { name: 'Ask about this' })).not.toBeInTheDocument()

    // The composer is focused a frame after the quote lands: real timers from here.
    vi.useRealTimers()
    act(() => { quote.click() })
    const composer = screen.getByLabelText('Ask a side question') as HTMLTextAreaElement
    expect(composer.value).toBe('> archive\n\n')
    await waitFor(() => expect(composer).toHaveFocus())
    expect(screen.getByTestId('flying-quote')).toHaveTextContent('archive')
    expect(api.sideTurn).not.toHaveBeenCalled()
  })
})
