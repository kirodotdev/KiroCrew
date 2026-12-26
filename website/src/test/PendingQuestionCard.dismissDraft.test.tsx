import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { Provider } from 'react-redux'

vi.mock('../pages/chat/shared-crew/useRaisedBy', () => ({ useRaisedBy: () => '' }))
const restore = vi.hoisted(() => vi.fn())
vi.mock('../utils/composerRestore', async (actual) => ({
  ...(await actual<typeof import('../utils/composerRestore')>()),
  restoreToComposer: restore,
}))
import PendingQuestionCard from '../components/PendingQuestionCard'
import { createTestStore } from './helpers'
import { api, ApiError } from '../api/client'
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

  it('hands back the draft of a blocking ask whose retirement frame beat the dismiss reply', async () => {
    const store = withCard({ ask_id: 'ask-1' })
    vi.spyOn(api, 'answerQuestion').mockImplementation((() => {
      store.dispatch(resolveQuestionCard({ ask_id: 'ask-1' }))
      return Promise.resolve({ ok: true })
    }) as never)
    renderCard(store)
    typeAnswer('ap-south-1')
    dismiss()

    await waitFor(() => expect(store.getState().chat.questionRequestsInFlight?.['ask-1']).toBeFalsy())
    expect(restore).toHaveBeenCalledTimes(1)
    expect(restore).toHaveBeenCalledWith('chat-1', 'ap-south-1')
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
