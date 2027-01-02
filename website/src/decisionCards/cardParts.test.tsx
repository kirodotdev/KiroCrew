/** The parts a card draws besides its page: the big reading, the table of changes, and what each answer does. */
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { api } from '../api/client'
import { decisionCardsApi, type CardPage, type DecisionCard } from '../api/decisionCards'
import { sendIn } from '../test/decisionSend'
import { DecisionCardBody } from './DecisionCardBody'

const CARD: DecisionCard = {
  card_id: 'c1', open_id: 'o1', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose', title: 'Retry more?',
  answers: [
    { id: 'a', label: 'Retry three times', send: 'Go', effect: 'Fewer jobs fail.', recommended: true },
    { id: 'b', label: 'Keep one', send: 'No', effect: 'Nothing changes.' },
  ],
}
/** A third answer: the answers are picked first, then sent. */
const THREE = [...CARD.answers, { id: 'c', label: 'Ask me later', send: 'Later' }]
const onAnswer = vi.fn()
function Body({ card }: { card: DecisionCard }) {
  const [all, setAll] = useState(false)
  return <DecisionCardBody card={card} botName="Ada" titleId="t" evidenceNow all={all} onAll={setAll} onAnswer={onAnswer} />
}
function show(over: Partial<DecisionCard> = {}, page?: string) {
  vi.spyOn(decisionCardsApi, 'page').mockResolvedValue({ html: page ?? '' })
  return render(<QueryClientProvider client={new QueryClient()}><Body card={{ ...CARD, ...over, has_body: page !== undefined }} /></QueryClientProvider>).container
}
beforeEach(() => { vi.restoreAllMocks(); onAnswer.mockReset() })

describe('what each answer does', () => {
  it('stands under the answer\u2019s name, inside the answer that is pressed', () => {
    show({ answers: THREE })
    const [first, second] = screen.getAllByRole('radio')
    expect(first).toHaveTextContent('Retry three times')
    expect(within(first).getByTestId('decision-answer-effect')).toHaveTextContent('Fewer jobs fail.')
    expect(within(first).getByText('Recommended')).toBeInTheDocument()
    fireEvent.click(within(second).getByText('Nothing changes.'))
    expect(second).toHaveAttribute('aria-checked', 'true')
    fireEvent.click(screen.getByRole('button', { name: 'Keep one' }))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'b', 'Keep one')
  })

  it('stands in the button of a card with two answers, each name and effect once, and one press sends', () => {
    show()
    expect(screen.queryByRole('radio')).toBeNull()
    const button = screen.getByRole('button', { name: 'Keep one' })
    for (const words of ['Keep one', 'Nothing changes.', 'Retry three times', 'Fewer jobs fail.', 'Recommended']) expect(screen.getAllByText(words)).toHaveLength(1)
    expect(button).toHaveAccessibleDescription('Nothing changes.')
    expect(screen.getByRole('button', { name: 'Retry three times' })).toHaveAccessibleDescription('Recommended. Fewer jobs fail.')
    fireEvent.click(within(button).getByText('Nothing changes.'))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'b', 'Keep one')
  })

  it('is not there on a card whose answers say none: they are chips', () => {
    show({ answers: THREE.map(({ effect: _e, ...a }) => a) })
    expect(screen.queryByTestId('decision-answer-effect')).toBeNull()
    expect(screen.getByRole('radiogroup').className).toContain('flex-wrap')
  })
})

describe('Send', () => {
  it('says the picked answer\u2019s name, and is as wide as the longest so a pick never moves it', () => {
    const box = show({ answers: THREE })
    expect(sendIn(box)).toHaveTextContent(/^Retry three times$/)
    const widths = () => [...sendIn(box).querySelectorAll('span > span')].map(e => e.getAttribute('data-words') ?? e.textContent).sort()
    const before = widths()
    expect(before).toEqual(['Ask me later', 'Keep one', 'Retry three times', 'Send'])
    fireEvent.click(screen.getByRole('radio', { name: /Keep one/ }))
    expect(sendIn(box)).toHaveTextContent(/^Keep one$/)
    expect(widths()).toEqual(before)
  })
})

describe('answers with a picture', () => {
  const PICTURES = { a: 'data:image/png;base64,AA==', b: 'data:image/png;base64,BB==' }
  const answers = [
    { id: 'a', label: 'Blue', hint: 'calm', has_picture: true },
    { id: 'b', label: 'Red', hint: 'loud', has_picture: true },
  ]
  const draw = (page: object) => {
    vi.spyOn(decisionCardsApi, 'page').mockResolvedValue(page as CardPage)
    render(<QueryClientProvider client={new QueryClient()}><Body card={{ ...CARD, answers }} /></QueryClientProvider>)
  }

  it('are picked by their pictures and then sent, two of them too', async () => {
    draw({ html: '', pictures: PICTURES })
    await waitFor(() => expect(document.querySelectorAll('[role=radio] img')).toHaveLength(2))
    const [blue, red] = screen.getAllByRole('radio')
    expect(blue).toHaveTextContent('Bluecalm')
    expect(red.querySelector('img')).toHaveAttribute('src', PICTURES.b)
    fireEvent.click(red)
    expect(onAnswer).not.toHaveBeenCalled()
    fireEvent.click(screen.getByRole('button', { name: 'Red' }))
    expect(onAnswer).toHaveBeenCalledWith(expect.anything(), 'b', 'Red')
  })

  it('say which one is recommended beside its name, and never on its picture', () => {
    render(<QueryClientProvider client={new QueryClient()}><Body card={{ ...CARD, answers: answers.map(a => ({ ...a, recommended: a.id === 'a' })) }} /></QueryClientProvider>)
    const tag = screen.getByText('Recommended')
    expect(tag.previousElementSibling).toHaveTextContent(/^Blue$/)
    expect(tag.closest('.absolute')).toBeNull()
  })

  it('can be picked before their pictures are read, and hold their room', () => {
    draw({ html: '' })
    const [blue] = screen.getAllByRole('radio')
    expect(blue.querySelector('img')).toBeNull()
    expect(blue.querySelector('.aspect-\\[4\\/3\\]')).not.toBeNull()
    expect(blue).toHaveTextContent('Blue')
  })
})

describe('a card its Bot drew', () => {
  it('stands in the locked frame, edge to edge, over its answers', async () => {
    vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/x' })
    const box = show({ drawn: true }, '<p style="color:red">Up a third.</p>')
    const frame = await screen.findByTitle('Retry more?')
    expect(frame.closest('[data-card-band]')).not.toBeNull()
    // Not a note under the answers, and none of its words are the dashboard's own text.
    expect(box.textContent).not.toContain('Up a third.')
    expect(frame.compareDocumentPosition(screen.getAllByTestId('decision-answer-effect')[0])).toBe(Node.DOCUMENT_POSITION_FOLLOWING)
  })
})

describe('the facts of a card', () => {
  it('reads out which of the two big readings is now and which is after', () => {
    show({ big: { name: 'Failed jobs', now: '120', to: '4' } })
    const big = screen.getByTestId('decision-card-big')
    expect(big.textContent).toBe('Failed jobsNow: 120After: 4')
  })

  it('draws what changes as a table with a header for each row and column', () => {
    show({ chart: { type: 'changes', rows: [{ name: 'Retries', now: '1', to: '3' }, { name: 'Wait', now: '5 s', to: '30 s' }] } })
    expect(screen.getAllByRole('columnheader').map(e => e.textContent)).toEqual(['Now', 'After'])
    expect(screen.getAllByRole('rowheader').map(e => e.textContent)).toEqual(['Retries', 'Wait'])
    expect(screen.getAllByRole('cell').map(e => e.textContent).filter(Boolean)).toEqual(['1', '3', '5 s', '30 s'])
  })

  it('stand over the answers, with the page\u2019s words after them and the time of the check at the top', async () => {
    const box = show({ big: { name: 'Failed jobs', now: '120', to: '4' } }, '<p>From last week.</p><p>Checked 09:40.</p>')
    const words = await screen.findByText('From last week.')
    const after = (a: Element, b: Element) => !!(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING)
    expect(after(screen.getByTestId('decision-card-big'), words)).toBe(true)
    expect(after(words, screen.getAllByTestId('decision-answer-effect')[0])).toBe(true)
    expect(screen.getByTestId('decision-card-checked')).toHaveTextContent(/^Checked 09:40$/)
    expect(within(box.querySelector<HTMLElement>('[data-card-band]')!).queryByText(/Checked/)).toBeNull()
  })

  it('leave a page of plain words under the answers when the answers are the evidence', async () => {
    const plain = show({}, '<p>Only words.</p>')
    expect((await screen.findByText('Only words.')).closest('[data-testid=decision-card-note-text]')).not.toBeNull()
    expect(plain.querySelector('[data-card-band]')).toBeNull()
  })

  it('keep a page with a heading over the answers', async () => {
    show({}, '<h3>Why</h3><p>Words.</p>')
    expect((await screen.findByText('Words.')).closest('[data-card-band]')).not.toBeNull()
  })
})
