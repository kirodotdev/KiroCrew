/** What sends an answer: one press on a card with two answers, a pick and Send on any other, and never a press not meant for it. */
import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { DecisionCardBody } from './DecisionCardBody'
import type { DecisionAnswer, DecisionCard } from '../api/decisionCards'

const SHIP: DecisionAnswer = { id: 'a', label: 'Ship it to everyone today', send: 'Ship' }
const WAIT: DecisionAnswer = { id: 'b', label: 'Wait', send: 'Wait' }
const DROP: DecisionAnswer = { id: 'c', label: 'Drop', send: 'Drop' }
const onAnswer = vi.fn()

function show(answers: DecisionAnswer[], still?: () => boolean, over: Partial<DecisionCard> = {}) {
  const card = { card_id: 'c1', open_id: 'o1', slot: 'member-ada', owner_kind: 'bot', owner_name: 'ada', kind: 'choose', title: 'Ship it?', answers, ...over } as DecisionCard
  return render(<QueryClientProvider client={new QueryClient()}><DecisionCardBody card={card} botName="Ada" titleId="t" evidenceNow onAnswer={onAnswer} still={still} /></QueryClientProvider>).container
}
const names = (box: HTMLElement) => [...box.querySelectorAll('[data-decision-answers] button')].map(b => b.textContent)
const button = (name: string) => screen.getByRole('button', { name })
/** A finger's press on *el*: down, then the click its lift makes. */
const press = (el: HTMLElement, detail = 1) => { fireEvent.pointerDown(el); fireEvent.click(el, { detail }) }

beforeEach(() => { onAnswer.mockReset(); localStorage.clear() })

describe('a card with two answers', () => {
  it('has them as its two buttons, and one press sends', async () => {
    const box = show([SHIP, WAIT])
    expect(screen.queryByRole('radio')).toBeNull()
    expect(names(box)).toEqual([SHIP.label, WAIT.label])
    await userEvent.setup().click(button(SHIP.label))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'a', SHIP.label)
  })

  it.each([[true, false], [false, true]])('keeps its Bot\u2019s order, whichever is recommended (%s, %s)', (first, last) => {
    expect(names(show([{ ...SHIP, recommended: first }, { ...WAIT, recommended: last }]))).toEqual([SHIP.label, WAIT.label])
  })

  it('fills the recommended one, and says so', () => {
    show([{ ...SHIP, recommended: true }, WAIT])
    expect(button(SHIP.label)).toHaveAttribute('data-decision-send')
    expect(button(SHIP.label)).toHaveAttribute('aria-description', 'Recommended')
    expect(button(WAIT.label)).not.toHaveAttribute('data-decision-send')
  })

  it('says all of a name: no button cuts its words', () => {
    const box = show([SHIP, WAIT])
    for (const b of box.querySelectorAll('[data-decision-answers] button')) expect(b.outerHTML).not.toMatch(/truncate|line-clamp|whitespace-nowrap/)
  })

  it('sends the words while a reply is typed, by one Send', async () => {
    const user = userEvent.setup()
    const box = show([SHIP, WAIT])
    await user.click(button('Type a reply'))
    expect(names(box)).toEqual(['Send'])
    await user.keyboard('Only Ann')
    await user.click(button('Send'))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), '_typed', 'Only Ann')
  })
})

it.each<[string, DecisionAnswer[], string[]]>([
  ['two answers', [SHIP, WAIT], ['Type a reply', SHIP.label, 'Wait']],
  ['three answers', [SHIP, WAIT, DROP], ['Type a reply', 'Send']],
])('has no Later and no divider, also on a card an older gateway says has one: %s', (_, answers, line) => {
  const row = show(answers, undefined, { has_later: true } as Partial<DecisionCard>).querySelector('[data-decision-actions]')!
  expect([...row.querySelectorAll('button, [role=button]')].map(b => b.textContent)).toEqual(line)
  expect(row.querySelector('[data-decision-divider]')).toBeNull()
})

describe('a card whose answers are picked first', () => {
  it.each<[string, DecisionAnswer[]]>([
    ['three answers', [SHIP, WAIT, DROP]],
    ['an answer with a picture', [SHIP, { ...WAIT, has_picture: true }]],
    ['an answer that cannot be taken back', [SHIP, { ...WAIT, final: true }]],
  ])('sends the pick, not at the pick: %s', (_, answers) => {
    show(answers)
    expect(button('Send')).toBeDisabled()
    press(screen.getByRole('radio', { name: 'Wait' }))
    expect(onAnswer).not.toHaveBeenCalled()
    press(button('Wait'))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'b', 'Wait')
  })

  it('recommends nothing and picks nothing beside an answer that cannot be taken back', () => {
    show([{ ...SHIP, recommended: true }, { ...WAIT, final: true }])
    expect(screen.queryByText('Recommended')).toBeNull()
    expect(screen.getAllByRole('radio').some(r => r.getAttribute('aria-checked') === 'true')).toBe(false)
    expect(button('Send')).toBeDisabled()
  })

  it('does not pick the only answer when it cannot be taken back, and says its name once', () => {
    show([{ ...WAIT, final: true }])
    expect(button('Send')).toBeDisabled()
    press(screen.getByRole('radio', { name: 'Wait' }))
    expect(screen.queryByRole('button', { name: 'Wait' })).toBeNull()
    press(button('Send'))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'b', 'Wait')
  })
})

describe('a card with one answer', () => {
  it.each<[string, Partial<DecisionAnswer>, string | null]>([
    ['its name alone', {}, null],
    ['what it does', { effect: 'It waits a day.' }, 'It waits a day.'],
    ['a picture', { has_picture: true, hint: 'As it is' }, 'As it is'],
  ])('has its name on its button and nowhere else, and one press sends: %s', (_, more, words) => {
    const box = show([{ ...WAIT, ...more }])
    expect(screen.queryByRole('radio')).toBeNull()
    expect(screen.getAllByText('Wait')).toHaveLength(1)
    expect(names(box)).toEqual(['Wait'])
    if (words) expect(screen.getByText(words)).toBeInTheDocument()
    else expect(screen.queryByTestId('decision-answer-effect')).toBeNull()
    press(button('Wait'))
    expect(onAnswer).toHaveBeenCalledExactlyOnceWith(expect.anything(), 'b', 'Wait')
  })
})

describe('a press not meant for the card', () => {
  let still = true
  beforeEach(() => { still = true })
  const two = () => show([SHIP, WAIT], () => still)

  it('does not count while the card moves', () => {
    two()
    still = false
    press(button('Wait'))
    fireEvent.click(button('Wait'))
    expect(onAnswer).not.toHaveBeenCalled()
  })

  it('does not count when the finger came down before the card stood', () => {
    two()
    still = false
    fireEvent.pointerDown(button('Wait'))
    still = true
    fireEvent.click(button('Wait'), { detail: 1 })
    expect(onAnswer).not.toHaveBeenCalled()
    press(button('Wait'))
    expect(onAnswer).toHaveBeenCalledOnce()
  })

  it('sends once at a double click', () => {
    two()
    press(button('Wait'), 1)
    press(button('Wait'), 2)
    expect(onAnswer).toHaveBeenCalledOnce()
  })

  it('takes no key held down on from the card before', () => {
    two()
    expect(fireEvent.keyDown(button('Wait'), { key: 'Enter', repeat: true })).toBe(false)
    expect(fireEvent.keyDown(button('Wait'), { key: 'Enter' })).toBe(true)
  })
})
