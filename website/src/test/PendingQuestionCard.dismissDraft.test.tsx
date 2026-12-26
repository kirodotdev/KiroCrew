import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render, renderHook, screen, fireEvent, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'

vi.mock('../pages/chat/shared-crew/useRaisedBy', () => ({ useRaisedBy: () => '' }))
const restore = vi.hoisted(() => vi.fn())
vi.mock('../utils/composerRestore', async (actual) => ({
  ...(await actual<typeof import('../utils/composerRestore')>()),
  restoreToComposer: restore,
}))
import PendingQuestionCard from '../components/PendingQuestionCard'
import { createTestStore } from './helpers'
import { store as appStore, useAppSelector } from '../store'
import { useComposerCards } from '../hooks/useWebSocket'
import { api, ApiError } from '../api/client'
import { registerQuestionDraftTarget } from '../lib/questionDraftHandBack'
import { resolveQuestionCard, setQuestionCard } from '../store/chatSlice'

/** Dismiss hands a card's unsent answer back to the composer, as an expired card does, with no notice:
 *  the notice's words say the agent stopped waiting. */

const QUESTIONS = [{ question: 'Pick a region', options: [{ label: 'us-east-1' }, { label: 'eu-west-1' }] }]

const withCard = (identity: { ask_id: string } | { serverCardId: string }) =>
  createTestStore({
    chat: { activeSlot: 'chat-1', messages: [], pendingQuestions: { 'chat-1': { slot: 'chat-1', ...identity, questions: QUESTIONS } } },
  } as never)

const renderCard = (store: ReturnType<typeof createTestStore>) => render(
  <Provider store={store}>
    <PendingQuestionCard slotKey="chat-1" onFallbackSend={vi.fn()} />
  </Provider>,
)

const typeAnswer = (text: string) =>
  fireEvent.change(screen.getByPlaceholderText(/custom answer/i), { target: { value: text } })
const dismiss = () => fireEvent.click(screen.getByLabelText('Dismiss question without answering'))
const noticeOf = (store: ReturnType<typeof createTestStore>) => store.getState().chat.restoredQuestionNotices?.['chat-1']

describe('PendingQuestionCard dismiss with a draft', () => {
  beforeEach(() => { vi.restoreAllMocks(); restore.mockReset() })

  it.each([
    ['a blocking ask', { ask_id: 'ask-1' }, 'ok'],
    ['a blocking ask whose wait is gone (404)', { ask_id: 'ask-1' }, 404],
    ['a stateless card', { serverCardId: 'card-1' }, 'ok'],
    ['a stateless card the server no longer holds (404)', { serverCardId: 'card-1' }, 404],
  ] as const)('puts the typed answer of %s in the composer', async (_kind, identity, outcome) => {
    const reply = () => outcome === 'ok' ? Promise.resolve({ ok: true }) : Promise.reject(new ApiError(404, 'gone'))
    const answer = vi.spyOn(api, 'answerQuestion').mockImplementation(reply as never)
    const dismissCard = vi.spyOn(api, 'dismissQuestionCard').mockImplementation(reply as never)
    const store = withCard(identity)
    renderCard(store)
    typeAnswer('ap-south-1')
    dismiss()

    await waitFor(() => expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeUndefined())
    if ('ask_id' in identity) expect(answer).toHaveBeenCalledWith('ask-1', undefined)
    else expect(dismissCard).toHaveBeenCalledWith('chat-1', 'card-1')
    expect(restore).toHaveBeenCalledTimes(1)
    expect(restore).toHaveBeenCalledWith('chat-1', 'ap-south-1')
    expect(noticeOf(store)).toBeUndefined()
  })

  it('keeps the card and its draft, and hands nothing back, when the dismiss can be retried', async () => {
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(503, 'down'))
    const store = withCard({ ask_id: 'ask-1' })
    renderCard(store)
    typeAnswer('ap-south-1')
    dismiss()

    await waitFor(() => expect(screen.getByTestId('pending-question-error')).toBeInTheDocument())
    expect(store.getState().chat.pendingQuestions?.['chat-1']?.draftAnswers).toEqual({ 'Pick a region': 'ap-south-1' })
    expect(restore).not.toHaveBeenCalled()
  })

  it('leaves a card retired during a dismiss that 404s to the retirement hand-back', async () => {
    const store = withCard({ ask_id: 'ask-1' })
    vi.spyOn(api, 'answerQuestion').mockImplementation((() => {
      store.dispatch(resolveQuestionCard({ ask_id: 'ask-1' }))
      return Promise.reject(new ApiError(404, 'gone'))
    }) as never)
    renderCard(store)
    typeAnswer('ap-south-1')
    dismiss()

    await waitFor(() => expect(store.getState().chat.questionRequestsInFlight?.['ask-1']).toBeFalsy())
    await new Promise((settle) => setTimeout(settle, 0))
    expect(restore).not.toHaveBeenCalled()
  })

  it('hands back the draft as it stands when the dismiss lands, edits made meanwhile included', async () => {
    let land: (value: unknown) => void = () => {}
    vi.spyOn(api, 'answerQuestion').mockImplementation((() => new Promise((resolve) => { land = resolve })) as never)
    const store = withCard({ ask_id: 'ask-1' })
    renderCard(store)
    typeAnswer('ap-south-1')
    dismiss()
    typeAnswer('ap-south-2')
    land({ ok: true })

    await waitFor(() => expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeUndefined())
    expect(restore).toHaveBeenCalledTimes(1)
    expect(restore).toHaveBeenCalledWith('chat-1', 'ap-south-2')
  })

  /** Press -> edit -> retirement frame -> reply, on the app store with composerCards subscribed as
   *  useWebSocket does. The card is mounted only while its slot holds a question, as the desktop
   *  panel mounts it, so the frame unmounts it before the reply lands. */
  const frameFirst = async (slot: string, { compact = false, press = dismiss, reason = 'dismissed' } = {}) => {
    const hook = renderHook(() => useComposerCards(appStore.dispatch))
    const cards = hook.result.current
    const detach = appStore.subscribe(cards.onQuestionStateChange)
    const askId = `ask-${slot}`
    const Shown = () => useAppSelector((st) => st.chat.pendingQuestions?.[slot])
      ? (compact ? <PendingQuestionCard compact slotKey={slot} onFallbackSend={vi.fn()} /> : <PendingQuestionCard slotKey={slot} onFallbackSend={vi.fn()} />)
      : null
    try {
      act(() => { appStore.dispatch(setQuestionCard({ slot, ask_id: askId, questions: QUESTIONS })) })
      let land: (value: unknown) => void = () => {}
      vi.spyOn(api, 'answerQuestion').mockImplementation((() => new Promise((resolve) => { land = resolve })) as never)
      const view = render(<Provider store={appStore}><Shown /></Provider>)
      typeAnswer('ap-south-1')
      press()
      typeAnswer('ap-south-2')
      act(() => cards.onQuestionCardResolved({ slot, ask_id: askId, reason }))
      expect(screen.queryByPlaceholderText(/custom answer/i)).toBeNull()
      expect(restore).not.toHaveBeenCalled()
      land({ ok: true })
      await waitFor(() => expect(appStore.getState().chat.questionRequestsInFlight?.[askId]).toBeFalsy())
      expect(appStore.getState().chat.restoredQuestionNotices?.[slot]).toBeUndefined()
      view.unmount()
    } finally {
      detach()
      hook.unmount()
      act(() => { appStore.dispatch(resolveQuestionCard({ ask_id: askId })) })
    }
  }

  it('hands back the draft as it stood at the retirement frame when that frame beat the dismiss reply', async () => {
    await frameFirst('chat-race')
    expect(restore).toHaveBeenCalledTimes(1)
    expect(restore).toHaveBeenCalledWith('chat-race', 'ap-south-2')
  })

  it('hands a draft to the slot\u2019s registered target (the desktop panel) when the frame beat the dismiss reply', async () => {
    const handBack = vi.fn()
    const release = registerQuestionDraftTarget('panel-race', handBack)
    try { await frameFirst('panel-race', { compact: true }) } finally { release() }
    expect(handBack).toHaveBeenCalledTimes(1)
    expect(handBack).toHaveBeenCalledWith('ap-south-2')
    expect(restore).not.toHaveBeenCalled()
  })

  it('keeps an answer that went out when a withdrawal frame beat the submit reply', async () => {
    await frameFirst('submit-race', { press: () => fireEvent.click(screen.getByText('Submit')), reason: 'withdrawn' })
    expect(restore).not.toHaveBeenCalled()
  })

  it('hands a dismissed draft to the slot\u2019s registered target, not a chat composer', async () => {
    vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    const handBack = vi.fn()
    const release = registerQuestionDraftTarget('chat-1', handBack)
    try {
      const store = withCard({ ask_id: 'ask-1' })
      render(<Provider store={store}><PendingQuestionCard compact slotKey="chat-1" onFallbackSend={vi.fn()} /></Provider>)
      typeAnswer('ap-south-1')
      dismiss()
      await waitFor(() => expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeUndefined())
    } finally { release() }
    expect(handBack).toHaveBeenCalledTimes(1)
    expect(handBack).toHaveBeenCalledWith('ap-south-1')
    expect(restore).not.toHaveBeenCalled()
  })

  it('hands back the draft of a card a newer ask displaced during a dismiss that 404s', async () => {
    const store = withCard({ ask_id: 'ask-1' })
    vi.spyOn(api, 'answerQuestion').mockImplementation((() => {
      store.dispatch(setQuestionCard({ slot: 'chat-1', ask_id: 'ask-2', questions: [{ question: 'Pick a size', options: [{ label: 'small' }] }] }))
      return Promise.reject(new ApiError(404, 'gone'))
    }) as never)
    renderCard(store)
    typeAnswer('ap-south-1')
    dismiss()

    await waitFor(() => expect(store.getState().chat.questionRequestsInFlight?.['ask-1']).toBeFalsy())
    expect(restore).toHaveBeenCalledTimes(1)
    expect(restore).toHaveBeenCalledWith('chat-1', 'ap-south-1')
    expect(store.getState().chat.displacedQuestions?.['chat-1']?.['ask-1']).toBeUndefined()
    expect(store.getState().chat.pendingQuestions?.['chat-1']?.ask_id).toBe('ask-2')
  })

  it('leaves the composer alone when the card holds no draft', async () => {
    vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    const store = withCard({ ask_id: 'ask-1' })
    renderCard(store)
    dismiss()

    await waitFor(() => expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeUndefined())
    expect(restore).not.toHaveBeenCalled()
    expect(noticeOf(store)).toBeUndefined()
  })

  it('does not hand back an answer that was submitted', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    const store = withCard({ ask_id: 'ask-1' })
    renderCard(store)
    typeAnswer('ap-south-1')
    fireEvent.click(screen.getByText('Submit'))

    await waitFor(() => expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeUndefined())
    expect(answer).toHaveBeenCalledWith('ask-1', { 'Pick a region': 'ap-south-1' })
    expect(restore).not.toHaveBeenCalled()
  })
})
