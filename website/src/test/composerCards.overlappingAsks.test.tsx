/** Two asks open at once on one chat: the gateway keeps both, the composer band
 *  shows one. The replaced ask must come back after the visible one leaves, and
 *  a reconnect re-listing both must keep the visible card's typed answer. */
import { describe, it, expect, vi, afterEach } from 'vitest'
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'
vi.mock('../pages/chat/shared-crew/useRaisedBy', () => ({ useRaisedBy: () => '' }))
import PendingQuestionCard from '../components/PendingQuestionCard'
import { store } from '../store'
import { api, ApiError } from '../api/client'
import { useComposerCards } from '../hooks/useWebSocket'
import { appendSlotMessage, clearQuestionCard, clearSlotState, setActiveSlot, resolveQuestionCard, setQuestionCard, setQuestionDraft, sseChatMessage } from '../store/chatSlice'

const SLOT = 'chat-overlap'
const older = { slot: SLOT, ask_id: 'ask-older', questions: [{ question: 'Older?', options: [{ label: 'x' }] }] }
const newer = { slot: SLOT, ask_id: 'ask-newer', questions: [{ question: 'Region?', options: [{ label: 'us-east-1' }] }] }
const native = { slot: SLOT, card_id: 'card-native', native: true, questions: newer.questions }
const middle = { slot: SLOT, ask_id: 'ask-middle', questions: [{ question: 'Middle?', options: [{ label: 'y' }] }] }
const stateless = { slot: SLOT, card_id: 'card-1', questions: newer.questions }
const card = () => store.getState().chat.pendingQuestions?.[SLOT]
const view = () => render(<Provider store={store}><PendingQuestionCard slotKey={SLOT} onFallbackSend={vi.fn()} /></Provider>)
/** The gateway's pending listing, JSON-parsed like the real fetch. */
const listing = (rows: object[]) => vi.spyOn(api, 'pendingQuestions').mockResolvedValue(JSON.parse(JSON.stringify(rows)))
/** One hook per test, subscribed to the store the way useWebSocket wires it. */
let mounted: { cards: ReturnType<typeof useComposerCards>; detach: () => void } | undefined
const hook = () => {
  if (!mounted) {
    const cards = renderHook(() => useComposerCards(store.dispatch)).result.current
    mounted = { cards, detach: store.subscribe(cards.onQuestionStateChange) }
  }
  return mounted.cards
}
const reconnect = async (rows: object[]) => {
  listing(rows)
  const cards = hook()
  await act(async () => { await cards.syncPendingQuestions() })
}
const typeDraft = async () => {
  const shown = view()
  fireEvent.change(screen.getByPlaceholderText(/custom answer/i), { target: { value: 'eu-west-1' } })
  await waitFor(() => expect(card()?.draftActive).toBe(true))
  shown.unmount() // the person switches to another chat; the draft stays in the store
}
const resolved = (row: { ask_id?: string; card_id?: string }) =>
  ({ slot: SLOT, ...(row.ask_id ? { ask_id: row.ask_id, reason: 'dismissed' } : { card_id: row.card_id }) })
/** A live `question_card` per row, then the last one's `question_card_resolved`; `left` is what the gateway still lists. */
const answerLast = (rows: Array<{ ask_id?: string; card_id?: string }>, left: object[]) => {
  const cards = hook()
  const reads = listing(left)
  act(() => { for (const row of rows) cards.onQuestionCard(row, false) })
  act(() => cards.onQuestionCardResolved(resolved(rows[rows.length - 1])))
  return reads
}

afterEach(() => {
  mounted?.detach(); mounted = undefined
  act(() => {
    store.dispatch(clearQuestionCard({ slot: SLOT })); store.dispatch(clearQuestionCard({ slot: SLOT, restored_notice: true }))
    for (const id of ['ask-older', 'ask-middle', 'ask-newer', 'card-native', 'card-1']) store.dispatch(resolveQuestionCard({ ask_id: id }))
  })
  vi.restoreAllMocks(); vi.useRealTimers()
})

describe('reconnect listing two asks for one chat', () => {
  it.each<[string, Array<Parameters<typeof setQuestionCard>[0]>, object[]]>([
    ['two asks', [older, newer], [older, newer]], ['three asks', [older, middle, newer], [older, middle, newer]],
    ['blocking asks listed before an older stateless card', [native, newer], [newer, native]],
  ])('keeps the visible card\u2019s typed answer for its remount: %s', async (_, shown, listed) => {
    for (const ask of shown) store.dispatch(setQuestionCard(ask))
    await typeDraft()
    await reconnect(listed)
    expect(card()?.ask_id).toBe('ask-newer')
    expect(card()?.draftAnswers).toEqual({ 'Region?': 'eu-west-1' })
    view()
    expect(screen.getByDisplayValue('eu-west-1')).toBeInTheDocument()
  })

  it('keeps a native card\u2019s draft protection, so a user frame does not retire it', async () => {
    store.dispatch(setQuestionCard(older)); store.dispatch(setQuestionCard(native))
    await typeDraft()
    await reconnect([older, native])
    store.dispatch(sseChatMessage({ slot: SLOT, role: 'user', content: 'from another tab' }))
    expect(card()?.serverCardId).toBe('card-native')
    expect(card()?.draftAnswers).toEqual({ 'Region?': 'eu-west-1' })
  })

  it('keeps a hidden native card\u2019s draft through a reconnect, for when the blocking ask over it is answered', async () => {
    store.dispatch(setQuestionCard(native)); await typeDraft()
    store.dispatch(setQuestionCard(older)) // the blocking ask takes the screen; the gateway keeps both
    await reconnect([older, native])
    expect(card()?.ask_id).toBe('ask-older')
    listing([native]); const cards = hook()
    act(() => cards.onQuestionCardResolved(resolved(older)))
    await waitFor(() => expect(card()?.serverCardId).toBe('card-native'))
    expect(card()?.draftAnswers).toEqual({ 'Region?': 'eu-west-1' })
  })

  it('leaves alone: a lone re-listed card keeps its entry; a cleared draft is not brought back', async () => {
    store.dispatch(setQuestionCard(newer)); await typeDraft()
    const entry = card()
    await reconnect([newer])
    expect(card()).toBe(entry)
    store.dispatch(setQuestionDraft({ slot: SLOT, answers: {} }))
    await reconnect([older, newer])
    expect(card()?.ask_id).toBe('ask-newer')
    expect(card()?.draftActive).toBeUndefined()
  })
})

describe('the other of two overlapping asks after one is answered', () => {
  it('brings the replaced ask back, with its draft, once the newer one is answered', async () => {
    store.dispatch(setQuestionCard(older))
    store.dispatch(setQuestionDraft({ slot: SLOT, answers: { 'Older?': 'x' } }))
    const reads = answerLast([newer], [older])
    expect(reads).toHaveBeenCalledTimes(1)
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
    expect(card()?.draftAnswers).toEqual({ 'Older?': 'x' })
    view()
    expect(screen.getByText('Older?')).toBeInTheDocument()
  })

  it('brings back an ask a reconnect listing put under a second one for the same chat', async () => {
    await reconnect([older, newer])
    const reads = listing([older]), cards = hook()
    store.dispatch(clearQuestionCard({ slot: SLOT })) // this tab's own answer takes its card down first
    act(() => cards.onQuestionCardResolved(resolved(newer)))
    expect(reads).toHaveBeenCalledTimes(2) // the reconnect's read, then one more
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
  })

  it('brings a blocking ask back once a native card over it retires, the reverse, and past a second stateless card', async () => {
    answerLast([older, native], [older])
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
    store.dispatch(clearQuestionCard({ slot: SLOT }))
    const reads = answerLast([native, older], [native])
    await waitFor(() => expect(card()?.serverCardId).toBe('card-native'))
    expect(reads).toHaveBeenCalledTimes(2)
    store.dispatch(clearQuestionCard({ slot: SLOT }))
    answerLast([older, { ...native, card_id: 'card-1' }, native], [older])
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
    expect(reads).toHaveBeenCalledTimes(3)
  })

  it('retries a failed read, backing off, until the replaced ask is back, then stops', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout'] })
    const cards = hook(), err = new Error('offline')
    const reads = vi.spyOn(api, 'pendingQuestions').mockRejectedValueOnce(err).mockRejectedValueOnce(err).mockResolvedValue(JSON.parse(JSON.stringify([older])))
    await act(async () => { cards.onQuestionCard(older, false); cards.onQuestionCard(newer, false); cards.onQuestionCardResolved(resolved(newer)); await vi.advanceTimersByTimeAsync(1500) })
    expect(card()?.ask_id).toBe('ask-older')
    await act(async () => { await vi.advanceTimersByTimeAsync(10000) })
    expect(reads).toHaveBeenCalledTimes(3)
  })

  it('hands a hidden ask\u2019s draft back when it expires or a reconnect no longer lists it, not a stateless card\u2019s', async () => {
    const cards = hook(), paths: Array<[typeof older | typeof stateless, () => Promise<unknown>, string?]> = [[older, () => reconnect([newer]), 'restored'],
      [older, async () => act(() => cards.onQuestionCardResolved({ ...resolved(older), reason: 'expired' })), 'restored'], [stateless, () => reconnect([newer])]]
    for (const [hidden, gone, kind] of paths) {
      act(() => cards.onQuestionCard(hidden, false)); store.dispatch(setQuestionDraft({ slot: SLOT, answers: { 'Older?': 'x' } })); act(() => cards.onQuestionCard(newer, false))
      await gone()
      expect(store.getState().chat.restoredQuestionNotices?.[SLOT]?.kind).toBe(kind)
      act(() => { store.dispatch(clearQuestionCard({ slot: SLOT, restored_notice: true })); store.dispatch(resolveQuestionCard({ ask_id: 'ask-newer' })) })
    }
  })

  it('brings a blocking ask back when this tab clears a drafted stateless card the gateway already retired', async () => {
    const cards = hook(), reads = listing([older])
    act(() => { cards.onQuestionCard(older, false); cards.onQuestionCard(stateless, false) })
    store.dispatch(setQuestionDraft({ slot: SLOT, answers: { 'Region?': 'eu-west-1' } }))
    act(() => cards.onQuestionCardResolved(resolved(stateless))) // another tab dismissed it; the draft spares it here
    expect(card()?.serverCardId).toBe('card-1')
    vi.spyOn(api, 'dismissQuestionCard').mockRejectedValue(new ApiError(404, 'gone'))
    view()
    fireEvent.click(screen.getByLabelText('Dismiss question without answering'))
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
    expect(reads).toHaveBeenCalledTimes(1)
  })

  it('does not put back a stateless card this tab just answered, when the listing still holds it', async () => {
    let late!: (rows: unknown) => void
    const cards = hook(), reads = vi.spyOn(api, 'pendingQuestions').mockResolvedValue(JSON.parse(JSON.stringify([older, stateless]))) // served before the answer's send retires it
      .mockResolvedValueOnce(JSON.parse(JSON.stringify([older, stateless])))
      .mockImplementationOnce(() => new Promise((resolve) => { late = resolve }))
    act(() => { cards.onQuestionCard(older, false); cards.onQuestionCard(stateless, false) })
    await act(async () => {
      store.dispatch(clearQuestionCard({ slot: SLOT })) // the answer is sent, the card cleared
      const reconnect = cards.syncPendingQuestions() // a reconnect's read, answered after the first
      await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
      late(JSON.parse(JSON.stringify([older, stateless])))
      await reconnect
    })
    expect(reads).toHaveBeenCalledTimes(2)
    expect(card()?.ask_id).toBe('ask-older')
    expect(store.getState().chat.displacedQuestions?.[SLOT]).not.toHaveProperty('card-1')
  })

  it('brings back a stateless card the listing still holds on a later read, as after a cancelled answer', async () => {
    listing([older, stateless]); const cards = hook()
    act(() => { cards.onQuestionCard(older, false); cards.onQuestionCard(stateless, false) })
    act(() => { store.dispatch(clearQuestionCard({ slot: SLOT })) })
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
    act(() => cards.onQuestionCardResolved(resolved(older)))
    listing([stateless])
    act(() => { store.dispatch(appendSlotMessage({ slot: SLOT, message: { role: 'error', content: 'send failed', cls: '' } })) })
    await act(async () => { await cards.syncPendingQuestions() }) // an error row or any other read keeps it off
    expect(card()).toBeUndefined()
    await act(async () => { await cards.syncPendingQuestions('other') }) // another chat's queue_cancel
    expect(card()).toBeUndefined()
    await act(async () => { await cards.syncPendingQuestions(SLOT) }) // queue_cancel's read
    expect(card()?.serverCardId).toBe('card-1')
  })

  it('does not put back an answered card from a read that started before the card arrived', async () => {
    let early!: (rows: unknown) => void
    const cards = hook(), reads = vi.spyOn(api, 'pendingQuestions').mockResolvedValue(JSON.parse(JSON.stringify([older])))
      .mockImplementationOnce(() => new Promise((resolve) => { early = resolve }))
    await act(async () => {
      const reconnect = cards.syncPendingQuestions() // in flight before either card arrives
      cards.onQuestionCard(older, false); cards.onQuestionCard(stateless, false)
      store.dispatch(clearQuestionCard({ slot: SLOT })) // answered; its send has not landed
      await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
      early(JSON.parse(JSON.stringify([older, stateless])))
      await reconnect
    })
    expect(reads).toHaveBeenCalledTimes(2)
    expect(card()?.ask_id).toBe('ask-older')
    expect(store.getState().chat.displacedQuestions?.[SLOT]).not.toHaveProperty('card-1')
  })

  it('brings back a listed ask that a newer live card kept off screen during a reconnect', async () => {
    const cards = hook()
    const reads = vi.spyOn(api, 'pendingQuestions')
      .mockImplementationOnce(async () => { cards.onQuestionCard(newer, false); return JSON.parse(JSON.stringify([older])) })
      .mockResolvedValue(JSON.parse(JSON.stringify([older])))
    await act(async () => { await cards.syncPendingQuestions() })
    expect(card()?.ask_id).toBe('ask-newer')
    act(() => cards.onQuestionCardResolved(resolved(newer)))
    await waitFor(() => expect(card()?.ask_id).toBe('ask-older'))
    expect(reads).toHaveBeenCalledTimes(2)
  })

  it('shows the newer ask again after a chat-state clear, which answered nothing', async () => {
    const cards = hook()
    act(() => { cards.onQuestionCard(older, false); cards.onQuestionCard(newer, false) })
    act(() => { store.dispatch(setActiveSlot(SLOT)); store.dispatch(clearSlotState()); store.dispatch(setActiveSlot(null)) })
    await reconnect([older, newer])
    expect(card()?.ask_id).toBe('ask-newer')
  })

  it('leaves alone: a replaced ask retired while the socket was down is not read back', async () => {
    store.dispatch(setQuestionCard(older)); store.dispatch(setQuestionCard(newer))
    await reconnect([newer])
    const reads = listing([]), cards = hook()
    act(() => cards.onQuestionCardResolved(resolved(newer)))
    expect(reads).toHaveBeenCalledTimes(1) // the reconnect's read only
  })

  it('leaves alone: a lone ask, a re-delivery, a stateless card over a stateless one, another chat, a replaced ask retired while hidden', () => {
    const reads = answerLast([older], [])
    answerLast([older, older], [])
    answerLast([{ ...native, card_id: 'card-1' }, native], [])
    const cards = hook()
    act(() => { cards.onQuestionCard(older, false); cards.onQuestionCard(newer, false) })
    act(() => cards.onQuestionCardResolved({ slot: 'chat-other', ask_id: 'ask-other', reason: 'answered' }))
    act(() => cards.onQuestionCardResolved(resolved(older))) // answered elsewhere while hidden
    expect(card()?.ask_id).toBe('ask-newer')
    act(() => cards.onQuestionCardResolved(resolved(newer)))
    expect(card()).toBeUndefined()
    expect(reads).not.toHaveBeenCalled()
  })
})
