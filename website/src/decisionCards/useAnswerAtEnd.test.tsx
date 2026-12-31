import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { Provider } from 'react-redux'
import { useRef } from 'react'

const answer = vi.hoisted(() => vi.fn())
vi.mock('../api/decisionCards', async (importOriginal) => {
  const real = await importOriginal<typeof import('../api/decisionCards')>()
  return { ...real, decisionCardsApi: { ...real.decisionCardsApi, list: () => Promise.resolve({ epoch: 1, seq: 0, cards: [] }), answer } }
})
vi.mock('../hooks/usePreviewFlag', () => ({ usePreviewFlag: () => true }))
vi.mock('../hooks/usePreviewFlagServerSync', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../hooks/usePreviewFlagServerSync')>()),
  whenPreviewFlagSaved: () => Promise.resolve(),
}))

import type { DecisionCard } from '../api/decisionCards'
import { SCROLL_SETTLE_MS } from '../hooks/virtualizer/FollowController'
import { saveChatConfig, loadChatConfig } from '../pages/chat/ChatSettings'
import { store } from '../store'
import { RETRY_FIRST_MS } from './deliverAnswer'
import { useAnswerAtEnd } from './useAnswerAtEnd'
import { useDecisionCards } from './useDecisionCards'

const CARD: DecisionCard = {
  card_id: 'a'.repeat(32), open_id: 'open-1', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', created_at: '2030-01-01T00:00:00Z',
  kind: 'choose', title: 'a', subtitle: '', answers: [{ id: 'go', label: 'Go', send: 'Go' }], has_later: false,
}

/** A chat on *slot* and the tray beside it, as the page mounts them: apart from each other. The chat's follow is off at first. */
function mount(slot: string) {
  const toEnd = vi.fn(), chat = { follows: false }, tray: { answer?: ReturnType<typeof useDecisionCards>['answer']; note?: () => void } = {}
  function Chat({ atEnd, rows }: { atEnd: boolean; rows: boolean }) {
    const scrollerRef = useRef<HTMLDivElement | null>(null), listRef = useRef({ getFollow: () => chat.follows, scrollToBottom: toEnd })
    tray.note = useAnswerAtEnd({ slot, isAtBottom: atEnd, scrollerRef, listRef })
    return rows ? <div ref={scrollerRef} data-testid="scroller" /> : null
  }
  function Tray() { tray.answer = useDecisionCards().answer; return null }
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const ui = (atEnd: boolean, rows = true) => <Provider store={store}><QueryClientProvider client={qc}><Chat atEnd={atEnd} rows={rows} /><Tray /></QueryClientProvider></Provider>
  // The rows come after the chat, as they do from the gateway.
  const r = render(ui(true, false))
  r.rerender(ui(true))
  const scroller = r.getByTestId('scroller')
  return {
    toEnd, chat, scroller, note: () => tray.note!(),
    stands: (atEnd: boolean) => r.rerender(ui(atEnd)),
    wheel: (deltaY: number) => { fireEvent.wheel(scroller, { deltaY }) },
    press: () => act(() => { tray.answer!(CARD, 'go', 'Go') }),
  }
}

describe('a chat whose card is answered', () => {
  beforeEach(() => { vi.useFakeTimers(); answer.mockReset(); answer.mockReturnValue(new Promise(() => {})) })
  afterEach(() => { vi.useRealTimers(); saveChatConfig({ ...loadChatConfig(), scrollOnSend: true }) })

  it('goes to its end in the press, before the gateway answers', () => {
    const t = mount('member-ada')
    t.press()
    expect(t.toEnd).toHaveBeenCalledTimes(1)
  })

  it('stays where a reader who is far from the end reads', () => {
    const t = mount('member-ada')
    t.stands(false)
    t.press()
    expect(t.toEnd).not.toHaveBeenCalled()
  })

  it('stays where a reader who scrolled up a little reads', () => {
    const t = mount('member-ada')
    // Follow lets go on the scroll that comes after the wheel.
    t.chat.follows = true
    t.wheel(-60)
    fireEvent.scroll(t.scroller)
    t.chat.follows = false
    vi.advanceTimersByTime(SCROLL_SETTLE_MS * 10)
    fireEvent.scroll(t.scroller)
    t.press()
    expect(t.toEnd).not.toHaveBeenCalled()
  })

  it('goes to its end again for a reader who came back to it', () => {
    const t = mount('member-ada')
    t.wheel(-60)
    vi.advanceTimersByTime(SCROLL_SETTLE_MS * 2)
    t.wheel(60)
    t.chat.follows = true
    fireEvent.scroll(t.scroller)
    vi.advanceTimersToNextFrame()
    // The chat lets go once more, by itself.
    t.chat.follows = false
    t.press()
    expect(t.toEnd).toHaveBeenCalledTimes(1)
  })

  it('stays where a reader who dragged slowly reads', () => {
    const t = mount('member-ada')
    t.chat.follows = true
    fireEvent.pointerDown(t.scroller)
    // The answer still comes in while the thumb is held.
    vi.advanceTimersByTime(SCROLL_SETTLE_MS * 2)
    fireEvent.scroll(t.scroller)
    vi.advanceTimersToNextFrame()
    // The drag's scroll: the transcript lets go after this hook has heard it.
    fireEvent.scroll(t.scroller)
    t.chat.follows = false
    vi.advanceTimersToNextFrame()
    fireEvent.pointerUp(window)
    t.press()
    expect(t.toEnd).not.toHaveBeenCalled()
  })

  it('goes to its end after a press that scrolled nothing', () => {
    const t = mount('member-ada')
    t.chat.follows = true
    fireEvent.pointerDown(t.scroller)
    fireEvent.pointerUp(window)
    fireEvent.scroll(t.scroller)
    t.chat.follows = false
    vi.advanceTimersToNextFrame()
    t.press()
    expect(t.toEnd).toHaveBeenCalledTimes(1)
  })

  it('stays put after a scroll that only its pane heard', () => {
    const t = mount('member-ada')
    t.note()
    t.press()
    expect(t.toEnd).not.toHaveBeenCalled()
  })

  it('goes to its end for a reader who only scrolled down', () => {
    const t = mount('member-ada')
    t.wheel(60)
    t.press()
    expect(t.toEnd).toHaveBeenCalledTimes(1)
  })

  it('is not moved again by a later try of the same answer', async () => {
    answer.mockRejectedValueOnce(new TypeError('Failed to fetch'))
    const t = mount('member-ada')
    t.press()
    await act(async () => { await vi.advanceTimersByTimeAsync(RETRY_FIRST_MS * 2) })
    expect(answer).toHaveBeenCalledTimes(2)
    expect(t.toEnd).toHaveBeenCalledTimes(1)
  })

  it('stays put for a card of another chat', () => {
    const t = mount('member-bo')
    t.press()
    expect(t.toEnd).not.toHaveBeenCalled()
  })

  it('stays put with "scroll on send" off', () => {
    saveChatConfig({ ...loadChatConfig(), scrollOnSend: false })
    const t = mount('member-ada')
    t.press()
    expect(t.toEnd).not.toHaveBeenCalled()
  })
})
