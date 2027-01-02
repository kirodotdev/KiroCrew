/**
 * The compact `ask_question` card (`PendingQuestionCard compact`), as the
 * desktop agent's panel shows it: the header as a prefix, pill choices (boxes
 * for `multiSelect`), one answer row, pages in the head, `{n} still
 * unanswered` on the last page, the count only near the limit, and no help
 * line on screen. Submit, Next and Enter in the answer take no press while the
 * card's arm runs; nothing takes the focus when it comes. Without the prop the
 * chat's card is drawn, and the chat's own cases stay in
 * `PendingQuestionCard.test.tsx`.
 */
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { i18next } from '../i18n/all'
import { Provider } from 'react-redux'

// The raised-by label reads the Shared Crew decisions; this file is about the card itself.
vi.mock('../pages/chat/shared-crew/useRaisedBy', () => ({ useRaisedBy: () => '' }))
import PendingQuestionCard from '../components/PendingQuestionCard'
import { ARM_MS } from '../components/pressArm'
import { createTestStore } from './helpers'
import { setQuestionCard, setQuestionDraft } from '../store/chatSlice'
import { api, ApiError } from '../api/client'
import { ASK_MAX_ANSWER_LEN } from '../utils/askQuestionTool'
import { i18nT } from '../i18n/t'
import { edgeMask } from '../components/chat-input/CuedScrollBox'
import { installInitialResizeObserver } from './initialResizeObserver'

type Q = { question: string; header?: string; options: { label: string; description?: string; short?: string }[]; multiSelect?: boolean; choicesOnly?: boolean }

const ONE: Q[] = [{ question: 'Which note should I add it to?', header: 'Note', options: [{ label: 'Groceries' }, { label: 'Weekend list', description: 'Shared with the family' }] }]
const MANY: Q[] = [{ question: 'Which lists?', options: [{ label: 'Groceries' }, { label: 'Weekend' }, { label: 'Work' }], multiSelect: true }]
const PAGES: Q[] = [
  { question: 'Which note?', options: [{ label: 'Groceries' }, { label: 'Work' }] },
  { question: 'Which folder?', options: [{ label: 'Home' }, { label: 'Office' }] },
]

const storeWith = (questions: Q[], askId: string | null = 'ask-1') =>
  createTestStore({
    chat: {
      activeSlot: 'chat-1',
      messages: [],
      pendingQuestions: { 'chat-1': { slot: 'chat-1', ...(askId ? { ask_id: askId } : { serverCardId: 'card-1' }), questions } },
    },
  } as never)

function mount(questions: Q[], { store = null as ReturnType<typeof storeWith> | null, askId = 'ask-1' as string | null, compact = true, locked = false } = {}) {
  store ??= storeWith(questions, askId)
  const onFallbackSend = vi.fn()
  const onDirectSend = vi.fn()
  const view = render(
    <Provider store={store}>
      {compact
        ? <PendingQuestionCard slotKey="chat-1" onFallbackSend={onFallbackSend} onDirectSend={onDirectSend} compact locked={locked} lead={<span data-testid="lead" />} />
        : <PendingQuestionCard slotKey="chat-1" onFallbackSend={onFallbackSend} onDirectSend={onDirectSend} locked={locked} />}
    </Provider>,
  )
  return { store, view, onFallbackSend, onDirectSend }
}

const card = () => screen.getByTestId('compact-question-card')
const choice = (label: string) => within(screen.getByTestId('compact-question-choices')).getByRole('button', { name: label })
const submit = () => screen.getByTestId('compact-question-submit')
const answerBox = () => screen.getByRole('textbox', { name: i18nT('components.questionCard.custom_answer') })
const after = (ms: number) => act(() => { vi.advanceTimersByTime(ms) })

/** Make the card's box with test id *id* (its body by default) hold 400 px
 *  more than it shows, as layout would (the DOM in tests has none). */
function clipBody(id = 'compact-question-body') {
  const body = (el: HTMLElement) => el.dataset?.testid === id
  const sh = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'scrollHeight')
  const ch = Object.getOwnPropertyDescriptor(HTMLElement.prototype, 'clientHeight')
  Object.defineProperty(HTMLElement.prototype, 'scrollHeight', { configurable: true, get() { return body(this) ? 520 : 0 } })
  Object.defineProperty(HTMLElement.prototype, 'clientHeight', { configurable: true, get() { return body(this) ? 120 : 0 } })
  // The edge hook takes its first measurement from the observer's first
  // delivery, as a browser makes it.
  installInitialResizeObserver()
  onTestFinished(() => {
    vi.unstubAllGlobals()
    if (sh) Object.defineProperty(HTMLElement.prototype, 'scrollHeight', sh)
    else delete (HTMLElement.prototype as { scrollHeight?: number }).scrollHeight
    if (ch) Object.defineProperty(HTMLElement.prototype, 'clientHeight', ch)
    else delete (HTMLElement.prototype as { clientHeight?: number }).clientHeight
  })
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
})

afterEach(() => {
  vi.useRealTimers()
  vi.restoreAllMocks()
})

describe('PendingQuestionCard compact: one question', () => {
  it('draws the head row, the pills and one answer row, with nothing focused', () => {
    mount(ONE)
    expect(document.activeElement).toBe(document.body)
    expect(within(card()).getByTestId('lead')).toBeInTheDocument()
    // The agent's header is content: a quiet uppercase prefix before the question.
    const header = screen.getByTestId('compact-question-header')
    expect(header).toHaveTextContent('Note')
    expect(header).toHaveClass('uppercase', 'text-muted', 'text-[11px]')
    expect(header.parentElement).toHaveTextContent('NoteWhich note should I add it to?')
    // The choices group is named by the question.
    expect(screen.getByRole('group', { name: 'Which note should I add it to?' })).toBe(screen.getByTestId('compact-question-choices'))
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'false')
    expect(choice('Groceries')).toHaveClass('rounded-[12px]', 'w-full')
    // A choice's description shows under its label, and is no part of its name.
    expect(within(choice('Weekend list')).getByTestId('compact-question-description')).toHaveTextContent('Shared with the family')
    expect(choice('Weekend list')).toHaveAccessibleDescription('Shared with the family')
    expect(answerBox()).toHaveAttribute('placeholder', i18nT('components.questionCard.custom_answer'))
    const dismiss = screen.getByRole('button', { name: i18nT('components.questionCard.dismiss_question_without_answering') })
    expect(dismiss).toHaveTextContent(/^Dismiss$/)
    expect(submit()).toBeDisabled()
    // No pager on one question.
    expect(screen.queryByRole('button', { name: i18nT('components.questionCard.next_question') })).toBeNull()
  })

  it("a browser step's card is choices with round marks and Submit, with little text; the chat's card says all of it", () => {
    const step: Q[] = [{ question: 'Run a script?', options: [{ label: 'Allow', description: 'This step runs a script. It asks each time.', short: 'This step runs a script.' }, { label: 'Trust the site', description: 'It holds until this chat ends.', short: '' }, { label: 'Deny' }], choicesOnly: true }]
    const { view } = mount(step)
    expect(within(choice('Allow')).getByTestId('compact-question-description')).toHaveTextContent(/^This step runs a script\.$/)
    expect(choice('Allow')).toHaveAccessibleDescription('This step runs a script.')
    expect(screen.getAllByTestId('compact-question-description')).toHaveLength(1)
    for (const label of ['Allow', 'Trust the site', 'Deny']) expect(choice(label).querySelector('.rounded-full')).not.toBeNull()
    expect(screen.queryByTestId('compact-question-dismiss')).toBeNull()
    expect(screen.queryByTestId('compact-question-dismiss-hint')).toBeNull()
    view.unmount()
    mount(step, { compact: false })
    expect(screen.getByText('This step runs a script. It asks each time.')).toBeInTheDocument()
    expect(screen.getByText('It holds until this chat ends.')).toBeInTheDocument()
  })

  it('a body the window cuts off fades its foot at rest, and its top once scrolled to the end, so the person sees which way the answers lie', () => {
    clipBody()
    mount(ONE)
    const body = screen.getByTestId('compact-question-body')
    expect(body).toHaveAttribute('data-more-below')
    expect(body).not.toHaveAttribute('data-more-above')
    expect(body.className).toContain(edgeMask({ top: false, bottom: true }))
    act(() => { body.scrollTop = 400; fireEvent.scroll(body) })
    expect(body).not.toHaveAttribute('data-more-below')
    expect(body).toHaveAttribute('data-more-above')
    expect(body.className).toContain(edgeMask({ top: true, bottom: false }))
    expect(body.className).not.toContain(edgeMask({ top: false, bottom: true }))
  })

  it('a card with no room for its answer row fades its foot, so the person sees the answers lie under it', () => {
    clipBody('compact-question-scroll')
    mount(ONE)
    const box = screen.getByTestId('compact-question-scroll')
    expect(within(box).getByTestId('compact-question-submit')).toBeInTheDocument()
    expect(box).toHaveAttribute('data-more-below')
    expect(box.className).toContain(edgeMask({ top: false, bottom: true }))
    act(() => { box.scrollTop = 400; fireEvent.scroll(box) })
    expect(box).not.toHaveAttribute('data-more-below')
    expect(box).toHaveAttribute('data-more-above')
  })

  it('a 500-character question keeps 96 pt of it in its own box, which fades its foot, over the choices; the answer row is pinned under the body', () => {
    clipBody('compact-question-text')
    const long = 'Before I add milk, which of these lists should I keep as they are, and which may I change? '.repeat(6).slice(0, 500)
    mount([{ question: long, options: [{ label: 'Keep' }, { label: 'Change' }] }])
    const text = screen.getByTestId('compact-question-text')
    expect(text).toHaveTextContent(long)
    expect(text).toHaveClass('max-h-24', 'overflow-y-auto')
    expect(text).toHaveAttribute('data-more-below')
    expect(text).not.toHaveAttribute('data-more-above')
    expect(text.className).toContain(edgeMask({ top: false, bottom: true }))
    act(() => { text.scrollTop = 400; fireEvent.scroll(text) })
    expect(text).toHaveAttribute('data-more-above')
    expect(text).not.toHaveAttribute('data-more-below')
    // The choices come next in the body; Dismiss, Submit and the Dismiss line
    // are outside it, in a row that does not scroll.
    const body = screen.getByTestId('compact-question-body')
    const answers = screen.getByTestId('compact-question-answers')
    expect(body).toContainElement(text)
    expect(body).toContainElement(screen.getByTestId('compact-question-choices'))
    for (const id of ['compact-question-answer', 'compact-question-dismiss', 'compact-question-submit', 'compact-question-dismiss-hint']) {
      expect(body, id).not.toContainElement(screen.getByTestId(id))
      expect(answers, id).toContainElement(screen.getByTestId(id))
    }
    expect(answers).toHaveClass('shrink-0')
    expect(answers.className).not.toMatch(/overflow/)
    expect(body.compareDocumentPosition(answers) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
  })

  it('a body that fits has no fade', () => {
    mount(ONE)
    const body = screen.getByTestId('compact-question-body')
    expect(body).not.toHaveAttribute('data-more-below')
    expect(body.className).not.toMatch(/mask-image/)
  })

  it('says what Dismiss does in a line on screen, as the chat card does; the selection rule is for assistive technology only', () => {
    mount(ONE)
    expect(screen.getByText(i18nT('components.questionCard.select_one_rule'))).toHaveClass('sr-only')
    const hint = screen.getByTestId('compact-question-dismiss-hint')
    expect(hint).toHaveTextContent(i18nT('components.questionCard.dismiss_hint_short'))
    expect(hint).not.toHaveClass('sr-only')
    expect(screen.getByRole('button', { name: i18nT('components.questionCard.dismiss_question_without_answering') })).toHaveAccessibleDescription(i18nT('components.questionCard.dismiss_hint_short'))
    expect(screen.queryByPlaceholderText(i18nT('components.questionCard.or_type_a_custom_answer'))).toBeNull()
  })

  it('the Dismiss line says one answer for one question, and counts several, which Dismiss skips all at once', () => {
    const many = 'Dismiss: the agent skips all 3 questions and goes on.'
    mount(ONE)
    expect(screen.getByTestId('compact-question-dismiss-hint').textContent).toBe('Dismiss: the agent goes on without your answer.')
    cleanup()
    mount([...PAGES, { question: 'Which tag?', options: [{ label: 'Home' }, { label: 'Office' }] }])
    expect(screen.getByTestId('compact-question-dismiss-hint')).toHaveTextContent(many)
    expect(screen.getByRole('button', { name: i18nT('components.questionCard.dismiss_question_without_answering') })).toHaveAccessibleDescription(many)
  })

  it('a pick puts a check on its pill and enables Submit', () => {
    mount(ONE)
    fireEvent.click(choice('Groceries'))
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'true')
    expect(choice('Groceries').querySelector('svg')).not.toBeNull()
    expect(choice('Weekend list').querySelector('svg')).toBeNull()
    expect(submit()).not.toBeDisabled()
  })

  it('Submit ignores a press while the arm runs, then answers through the wait', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    const { store } = mount(ONE)
    fireEvent.click(choice('Groceries'))
    expect(submit()).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(submit())
    after(ARM_MS - 1)
    fireEvent.click(submit())
    expect(answer).not.toHaveBeenCalled()
    after(1)
    expect(submit()).not.toHaveAttribute('aria-disabled')
    fireEvent.click(submit())
    expect(answer).toHaveBeenCalledExactlyOnceWith('ask-1', { 'Which note should I add it to?': 'Groceries' })
    vi.useRealTimers()
    await waitFor(() => expect(store.getState().chat.pendingQuestions?.['chat-1']).toBeUndefined())
  })

  it('Enter in the custom answer ignores the key while the arm runs, then submits', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount(ONE)
    fireEvent.change(answerBox(), { target: { value: 'The shared one' } })
    fireEvent.keyDown(answerBox(), { key: 'Enter', code: 'Enter' })
    expect(answer).not.toHaveBeenCalled()
    after(ARM_MS)
    fireEvent.keyDown(answerBox(), { key: 'Enter', code: 'Enter' })
    expect(answer).toHaveBeenCalledExactlyOnceWith('ask-1', { 'Which note should I add it to?': 'The shared one' })
    await act(async () => {})
  })

  it('Dismiss takes a press at once', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount(ONE)
    fireEvent.click(screen.getByTestId('compact-question-dismiss'))
    expect(answer).toHaveBeenCalledExactlyOnceWith('ask-1', undefined)
    await act(async () => {})
  })

  it('a host that holds the card closed disables Submit and Dismiss', () => {
    mount(ONE, { locked: true })
    after(ARM_MS)
    expect(submit()).toBeDisabled()
    expect(screen.getByTestId('compact-question-dismiss')).toBeDisabled()
  })

  it('Enter in a box that is partly scrolled out answers nothing and brings it into view, its words kept; one in full view answers', () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    // The scrolled box shows 100 px, and the answer box ends 10 px under it.
    let top = 82
    const at = (el: HTMLElement) => (el.dataset.testid === 'compact-question-scroll' ? [0, 100] : el.dataset.testid === 'compact-question-answer' ? [top, top + 28] : el.dataset.testid === 'compact-question-submit' ? [top + 2, top + 26] : [0, 1000])
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (this: HTMLElement) { const [t, b] = at(this); return new DOMRect(0, t, 340, b - t) })
    vi.spyOn(HTMLElement.prototype, 'offsetTop', 'get').mockImplementation(function (this: HTMLElement) { return at(this)[0] })
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) { const [t, b] = at(this); return b - t })
    vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(340)
    const shows = vi.fn(() => { top = 72 })
    mount(ONE)
    screen.getByTestId('compact-question-scroll').style.overflowY = 'auto'
    const box = answerBox()
    box.scrollIntoView = shows
    fireEvent.change(box, { target: { value: 'The shared one' } })
    after(ARM_MS)
    // An input method's Enter is its own.
    fireEvent.keyDown(box, { key: 'Enter', isComposing: true })
    expect(shows).not.toHaveBeenCalled()
    const enter = () => fireEvent.keyDown(box, { key: 'Enter' })
    expect(enter()).toBe(false)
    expect(shows).toHaveBeenCalledExactlyOnceWith({ block: 'nearest' })
    expect(box).toHaveValue('The shared one')
    // It moved, so its time starts over.
    fireEvent.scroll(screen.getByTestId('compact-question-scroll'))
    after(ARM_MS - 1)
    enter()
    expect(answer).not.toHaveBeenCalled()
    after(1)
    enter()
    expect(answer).toHaveBeenCalledTimes(1)
  })

  it('while the answer is on its way the box and the choices take no change; once it failed, typing goes on where it was', async () => {
    let fail: (reason: unknown) => void = () => {}
    const answer = vi.spyOn(api, 'answerQuestion').mockReturnValue(new Promise((_, reject) => { fail = reject }) as never)
    mount(ONE)
    after(ARM_MS)
    vi.useRealTimers()
    const user = userEvent.setup({ delay: null })
    await user.click(answerBox())
    await user.keyboard('The shared one{Enter}')
    expect(answer).toHaveBeenCalledExactlyOnceWith('ask-1', { 'Which note should I add it to?': 'The shared one' })
    await user.keyboard(' too')
    expect(answerBox()).toHaveValue('The shared one')
    expect(choice('Groceries')).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(choice('Groceries'))
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'false')
    expect(answerBox()).toHaveValue('The shared one')
    // On, so the focus never left.
    expect(answerBox()).toHaveFocus()
    await act(async () => { fail(new ApiError(500, 'down')) })
    expect(screen.getByTestId('pending-question-error')).toBeInTheDocument()
    expect(answerBox()).toHaveFocus()
    await user.keyboard(' too')
    expect(answerBox()).toHaveValue('The shared one too')
    fireEvent.click(choice('Groceries'))
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'true')
  })

  it('a failed answer says so under the card, at the words column', async () => {
    vi.spyOn(api, 'answerQuestion').mockRejectedValue(new ApiError(500, 'down'))
    mount(ONE)
    fireEvent.click(choice('Groceries'))
    after(ARM_MS)
    fireEvent.click(submit())
    vi.useRealTimers()
    const error = await screen.findByTestId('pending-question-error')
    expect(error.parentElement).toHaveClass('pl-(--da-words)')
    expect(card().compareDocumentPosition(error) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy()
    // The panel's inline notice, two lines at most, so a long error never
    // takes the card's room; the whole text is its tooltip.
    const message = error.querySelector<HTMLElement>('.line-clamp-2')
    expect(message?.title).toBeTruthy()
    expect(message?.title).toBe(message?.textContent)
  })
})

describe('PendingQuestionCard compact: several answers', () => {
  it('the pills carry boxes and any number can be on', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount(MANY)
    expect(screen.getByText(i18nT('components.questionCard.select_many_rule'))).toHaveClass('sr-only')
    // One in each row, never three buttons side by side.
    expect(screen.getByTestId('compact-question-choices')).toHaveClass('flex-col')
    for (const label of ['Groceries', 'Weekend', 'Work']) {
      const box = choice(label).querySelector('[aria-hidden="true"]')
      expect(box).toHaveClass('size-3', 'rounded-[3px]')
    }
    fireEvent.click(choice('Groceries'))
    fireEvent.click(choice('Work'))
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'true')
    expect(choice('Work')).toHaveAttribute('aria-pressed', 'true')
    expect(choice('Weekend')).toHaveAttribute('aria-pressed', 'false')
    expect(choice('Work').querySelector('[aria-hidden="true"]')).toHaveClass('bg-accent')
    after(ARM_MS)
    fireEvent.click(submit())
    expect(answer).toHaveBeenCalledExactlyOnceWith('ask-1', { 'Which lists?': 'Groceries, Work' })
    await act(async () => {})
  })
})

describe('PendingQuestionCard compact: pages', () => {
  it('puts the page in the head between Previous question and Next question', () => {
    mount(PAGES)
    const previous = screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') })
    const next = screen.getByRole('button', { name: i18nT('components.questionCard.next_question') })
    expect(previous).toBeDisabled()
    expect(next).not.toBeDisabled()
    expect(previous.parentElement).toHaveTextContent('1/2')
    // Said as the page changes, with the question's own words.
    const said = (n: number, words: string) => `${i18nT('components.questionCard.question_x_of_y', { current: n, total: 2 })} ${words}`
    expect(screen.getByText(said(1, 'Which note?'))).toHaveClass('sr-only')
    fireEvent.click(next)
    expect(screen.getByText(said(2, 'Which folder?')).closest('[aria-live="polite"]')).not.toBeNull()
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    expect(previous.parentElement).toHaveTextContent('2/2')
  })

  it('writes the page in the language\'s own digits', async () => {
    onTestFinished(async () => { await i18next.changeLanguage('en') })
    await i18next.changeLanguage('bn')
    mount(PAGES)
    expect(screen.getByRole('button', { name: i18nT('components.questionCard.next_question') }).parentElement).toHaveTextContent('১/২')
  })

  it('Next takes Submit\'s place until the last page, and ignores a press while the arm runs', () => {
    mount(PAGES)
    expect(screen.queryByTestId('compact-question-submit')).toBeNull()
    const next = screen.getByTestId('compact-question-next')
    expect(next).toBeDisabled()
    // A pick with a later question unanswered moves on by itself, as in the chat.
    fireEvent.click(choice('Groceries'))
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    const again = screen.getByTestId('compact-question-next')
    expect(again).not.toBeDisabled()
    expect(again).toHaveAttribute('aria-disabled', 'true')
    fireEvent.click(again)
    expect(screen.getByText('Which note?')).toBeInTheDocument()
    after(ARM_MS)
    fireEvent.click(screen.getByTestId('compact-question-next'))
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
  })

  // An approval takes the question's face until it is answered.
  it('a card that comes back opens where the person left it, its answers kept', () => {
    const { store, view } = mount(PAGES)
    fireEvent.click(choice('Groceries'))
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    view.unmount()
    const again = mount(PAGES, { store })
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    after(ARM_MS)
    fireEvent.click(choice('Home'))
    again.view.unmount()
    mount(PAGES, { store })
    // All answered: the last page, whose Submit it is.
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    expect(submit()).toBeInTheDocument()
  })

  it('on the last page, says how many are still unanswered under the answer row, and Submits once all are', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount(PAGES)
    expect(screen.queryByTestId('compact-question-unanswered')).toBeNull()
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.next_question') }))
    expect(screen.getByTestId('compact-question-unanswered')).toHaveTextContent(i18nT('components.questionCard.n_still_unanswered', { count: 2 }))
    // The pick moves on to the question still unanswered, as in the chat.
    fireEvent.click(choice('Office'))
    expect(screen.getByText('Which note?')).toBeInTheDocument()
    after(ARM_MS)
    fireEvent.click(choice('Work'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.next_question') }))
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    expect(screen.queryByTestId('compact-question-unanswered')).toBeNull()
    after(ARM_MS)
    fireEvent.click(submit())
    expect(answer).toHaveBeenCalledExactlyOnceWith('ask-1', { 'Which note?': 'Work', 'Which folder?': 'Office' })
    await act(async () => {})
  })
})

describe('PendingQuestionCard compact: a choice that says more', () => {
  const SAYS: Q[] = [{ question: 'Which note?', options: [{ label: 'Groceries', description: 'The list the family shares, with last week\'s items still on it' }, { label: 'Work' }] }, PAGES[1]]
  const more = () => within(choice('Groceries')).getByTestId('compact-question-description')

  it('shows the whole of it under its label from the start, as the chat\'s card does, and a focus or a press moves nothing', () => {
    mount(SAYS)
    expect(more()).toHaveTextContent('The list the family shares, with last week\'s items still on it')
    const look = more().className
    expect(look).not.toMatch(/line-clamp|truncate|max-h|overflow/)
    act(() => { choice('Groceries').focus() })
    fireEvent.pointerDown(choice('Groceries'), { pointerType: 'touch' })
    expect(more().className).toBe(look)
    expect(choice('Groceries')).toHaveAccessibleDescription('The list the family shares, with last week\'s items still on it')
  })

  it('a question whose choices say no more keeps them as pills on one line', () => {
    mount(PAGES)
    expect(choice('Work')).toHaveClass('rounded-full')
    expect(choice('Work')).not.toHaveClass('w-full')
  })
})

describe('PendingQuestionCard compact: a press and a key do one thing', () => {
  it('the second click of a double-click on a choice answers no other question, however slow, on the next page or on the card that takes this one\'s place; a new press does', () => {
    const { store } = mount(PAGES)
    const press = (el: HTMLElement, detail: number) => { fireEvent.mouseDown(el, { detail }); fireEvent.mouseUp(el, { detail }); fireEvent.click(el, { detail }) }
    press(choice('Groceries'), 1)
    after(ARM_MS * 3)
    press(choice('Home'), 2)
    expect(choice('Home')).toHaveAttribute('aria-pressed', 'false')
    act(() => { store.dispatch(setQuestionCard({ slot: 'chat-1', ask_id: 'ask-2', questions: ONE })) })
    after(ARM_MS * 3)
    press(choice('Groceries'), 3)
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'false')
    press(choice('Groceries'), 1)
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'true')
  })

  it('nor does it dismiss the question, when Dismiss came under it', () => {
    const resolve = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount(PAGES)
    fireEvent.mouseDown(choice('Groceries'), { detail: 1 })
    fireEvent.mouseUp(choice('Groceries'), { detail: 1 })
    fireEvent.click(choice('Groceries'), { detail: 1 })
    const dismiss = screen.getByRole('button', { name: i18nT('components.questionCard.dismiss_question_without_answering') })
    fireEvent.click(dismiss, { detail: 2 })
    expect(resolve).not.toHaveBeenCalled()
    fireEvent.click(dismiss, { detail: 1 })
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it('a key held down on a choice presses it once', () => {
    mount(PAGES)
    expect(fireEvent.keyDown(choice('Groceries'), { key: 'Enter' })).toBe(true)
    expect(fireEvent.keyDown(choice('Groceries'), { key: 'Enter', repeat: true })).toBe(false)
    // Keys that move, held, go on moving.
    for (const key of ['Tab', 'ArrowDown']) expect(fireEvent.keyDown(choice('Groceries'), { key, repeat: true })).toBe(true)
    // The answer box keeps its own repeats.
    expect(fireEvent.keyDown(answerBox(), { key: 'a', repeat: true })).toBe(true)
  })

  it('nor does a held Enter in the answer box answer the page it turned to', async () => {
    const resolve = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount(PAGES)
    fireEvent.click(choice('Groceries'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.next_question') }))
    fireEvent.click(choice('Home'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    after(ARM_MS)
    fireEvent.keyDown(answerBox(), { key: 'Enter' })
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    after(ARM_MS)
    fireEvent.keyDown(answerBox(), { key: 'Enter', repeat: true })
    expect(resolve).not.toHaveBeenCalled()
    await act(async () => { fireEvent.keyDown(answerBox(), { key: 'Enter' }) })
    expect(resolve).toHaveBeenCalledTimes(1)
  })

  it.each([
    [['Portland', 'Portland, OR', 'Seattle, WA', 'Berlin'], ['Portland, OR', 'Seattle, WA']],
    [['New York', 'New York, New York', 'Boston'], ['New York, New York', 'Boston']],
    [['Email', 'SMS', 'Phone', 'SMS, Phone'], ['Email', 'SMS', 'Phone']],
  ])('choices whose labels hold commas come back as the same choices when the card does: %j', (labels, picks) => {
    const cities: Q[] = [{ question: 'Which cities?', multiSelect: true, options: labels.map(label => ({ label })) }]
    const { store, view } = mount(cities)
    for (const label of picks) fireEvent.click(choice(label))
    view.unmount()
    mount(cities, { store })
    expect(labels.filter(label => choice(label).getAttribute('aria-pressed') === 'true')).toEqual(picks)
    expect(answerBox()).toHaveValue('')
  })

  it('typed text comes back as typed, whatever choice it names, and a pick as the pick', () => {
    const two: Q[] = [{ question: 'Which list?', options: [{ label: 'New' }, { label: 'Old' }] }, { question: 'Which ones?', multiSelect: true, options: [{ label: 'A' }, { label: 'B' }] }]
    const { store, view } = mount(two)
    fireEvent.change(answerBox(), { target: { value: 'New ' } })
    const drafts = () => store.getState().chat.pendingQuestions['chat-1'].draftAnswers
    expect(drafts()).toEqual({ 'Which list?': 'New ' })
    view.unmount()
    const again = mount(two, { store })
    // It opens at the first question still open; back to the first.
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    expect(answerBox()).toHaveValue('New ')
    expect(choice('New')).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(choice('New'))
    expect(drafts()).toEqual({ 'Which list?': ['New'] })
    again.view.unmount()
    // Joined text is typed text too: a string is never read as picks.
    act(() => { store.dispatch(setQuestionDraft({ slot: 'chat-1', answers: { 'Which list?': ['New'], 'Which ones?': 'A, B' } })) })
    mount(two, { store })
    expect(answerBox()).toHaveValue('A, B')
    expect(choice('A')).toHaveAttribute('aria-pressed', 'false')
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    expect(choice('New')).toHaveAttribute('aria-pressed', 'true')
    expect(answerBox()).toHaveValue('')
  })

  it('the next question starts at its first line, whatever this one was scrolled to', () => {
    mount(PAGES)
    const boxes = ['compact-question-scroll', 'compact-question-body', 'compact-question-text'].map(id => screen.getByTestId(id))
    for (const box of boxes) box.scrollTop = 40
    fireEvent.click(choice('Groceries'))
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
    expect(boxes.map(box => box.scrollTop)).toEqual([0, 0, 0])
  })

  it('a card nothing waits on that takes another\'s place, the same question, starts Submit\'s time over with the answer it kept', () => {
    const { store } = mount(ONE, { askId: null })
    fireEvent.click(choice('Groceries'))
    after(ARM_MS)
    expect(submit()).not.toHaveAttribute('aria-disabled')
    act(() => { store.dispatch(setQuestionCard({ slot: 'chat-1', card_id: 'card-2', native: true, questions: ONE })) })
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'true')
    expect(submit()).toHaveAttribute('aria-disabled', 'true')
    after(ARM_MS)
    expect(submit()).not.toHaveAttribute('aria-disabled')
  })

  it('a page the person turned with an arrow takes a pick at once', () => {
    mount(PAGES)
    fireEvent.click(choice('Groceries'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    fireEvent.click(choice('Work'))
    // It took the pick, and moved on to the question still unanswered.
    expect(screen.getByText('Which folder?')).toBeInTheDocument()
  })

  it.each([
    ['as it comes', [MANY[0]], false],
    ['on a page an arrow just turned to', [PAGES[0], MANY[0]], true],
  ])('a choice that turns no page takes the next press at once: %s', (_case, questions, turn) => {
    mount(questions)
    if (turn) fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.next_question') }))
    fireEvent.click(choice('Groceries'))
    fireEvent.click(choice('Work'))
    expect(choice('Groceries')).toHaveAttribute('aria-pressed', 'true')
    expect(choice('Work')).toHaveAttribute('aria-pressed', 'true')
  })

  it('a page that turned starts Submit\'s time over, the card\'s box the same', async () => {
    const answer = vi.spyOn(api, 'answerQuestion').mockResolvedValue({ ok: true } as never)
    mount([PAGES[0], { ...PAGES[1], multiSelect: true }])
    after(ARM_MS)
    fireEvent.click(choice('Groceries'))
    after(ARM_MS)
    fireEvent.click(choice('Home'))
    fireEvent.click(screen.getByRole('button', { name: i18nT('components.questionCard.previous_question') }))
    fireEvent.click(screen.getByTestId('compact-question-next'))
    expect(screen.getByText('Which note?')).toBeInTheDocument()
    after(ARM_MS)
    fireEvent.click(screen.getByTestId('compact-question-next'))
    fireEvent.click(submit())
    expect(answer).not.toHaveBeenCalled()
    after(ARM_MS)
    fireEvent.click(submit())
    expect(answer).toHaveBeenCalledTimes(1)
    await act(async () => {})
  })

  it.each([
    ['the compact card owns every Enter in its answer box: a card gone with it leaves nothing for the key to press', true],
    ['the chat\'s card leaves the key\'s default, as it did', false],
  ])('%s', (_card, compact) => {
    const { onDirectSend } = mount(ONE, { askId: null, compact })
    const box = answerBox()
    // Nothing typed: this Enter answers nothing, and is still the box's.
    expect(fireEvent.keyDown(box, { key: 'Enter', code: 'Enter' })).toBe(!compact)
    fireEvent.change(box, { target: { value: 'The shared one' } })
    after(ARM_MS)
    expect(fireEvent.keyDown(answerBox(), { key: 'Enter', code: 'Enter' })).toBe(!compact)
    expect(onDirectSend).toHaveBeenCalledTimes(1)
    expect(screen.queryByRole('textbox')).toBeNull()
  })

  it('while the host holds it closed, no choice and no answer box takes a press, and the note that says the agent goes on is gone', () => {
    mount(ONE)
    const hint = screen.getByTestId('compact-question-dismiss-hint')
    expect(screen.getByTestId('compact-question-dismiss')).toHaveAttribute('aria-describedby', hint.id)
    cleanup()
    mount(ONE, { locked: true })
    expect(choice('Groceries')).toBeDisabled()
    expect(answerBox()).toBeDisabled()
    expect(answerBox()).toHaveClass('disabled:opacity-30')
    expect(screen.queryByTestId('compact-question-dismiss-hint')).toBeNull()
    expect(screen.getByTestId('compact-question-dismiss')).not.toHaveAttribute('aria-describedby')
  })
})

describe('PendingQuestionCard compact: the answer\'s limit', () => {
  it('counts what is left only in the last 20 characters, and says when a paste is cut', () => {
    mount(ONE)
    const count = screen.getByTestId('custom-answer-chars-left')
    expect(count).toHaveAttribute('aria-live', 'polite')
    fireEvent.change(answerBox(), { target: { value: 'x'.repeat(ASK_MAX_ANSWER_LEN - 21) } })
    expect(count).toBeEmptyDOMElement()
    fireEvent.change(answerBox(), { target: { value: 'x'.repeat(ASK_MAX_ANSWER_LEN - 20) } })
    expect(count).toHaveTextContent(i18nT('components.questionCard.chars_left', { count: 20 }))
    fireEvent.change(answerBox(), { target: { value: 'x'.repeat(ASK_MAX_ANSWER_LEN) } })
    expect(count).toHaveTextContent(i18nT('components.questionCard.answer_at_limit', { count: ASK_MAX_ANSWER_LEN }))
    expect(answerBox()).toHaveAttribute('maxLength', String(ASK_MAX_ANSWER_LEN))
  })
})

describe('PendingQuestionCard without compact', () => {
  it('draws the chat\'s card, help line and placeholder included', () => {
    mount(ONE, { compact: false })
    expect(screen.queryByTestId('compact-question-card')).toBeNull()
    expect(screen.getByPlaceholderText(i18nT('components.questionCard.or_type_a_custom_answer'))).toBeInTheDocument()
    expect(screen.getAllByText(i18nT('components.questionCard.dismiss_hint')).some(el => !el.classList.contains('sr-only'))).toBe(true)
    // The chat's Submit takes a press at once.
    fireEvent.click(screen.getByText('Groceries'))
    expect(screen.getByText('Submit').closest('button')).not.toHaveAttribute('aria-disabled')
  })
})
