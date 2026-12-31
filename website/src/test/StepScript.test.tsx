import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen } from '@testing-library/react'
import CompactQuestionCard from '../components/CompactQuestionCard'
import QuestionCard from '../components/QuestionCard'

/* A browser step's card (`ExactCommand.StepScript`) in a room too short for its script: what
   an Allow runs must not end where the box does. jsdom lays nothing out, so rows of 20 px are laid out here, with
   the box's 8 px of padding over and under them: `boxPx` is the closed box's height,
   `roomPx` an opened one's, `cardPx` where the card around both cuts. */
const ROW = 20
const PAD = 8
let boxPx = 200
let roomPx = 400
let cardPx = 10_000
/** Rows that wrapping adds to the text. */
let wrapped = 0
const newlines = (text: string | null) => text!.split('\n').length - 1
const gapsIn = (els: Iterable<Element>) => [...els].filter(el => el.hasAttribute('data-gap')).reduce((n, el) => n + Number(el.getAttribute('data-gap')) - 1, 0)
const textPx = (box: Element) => ROW * (newlines(box.textContent) + 1 + wrapped - gapsIn(box.querySelectorAll('[data-gap]')))
const shownPx = (box: Element) => Math.min(textPx(box), box.closest('[data-open]') ? roomPx : boxPx)
function gapTop(gap: HTMLElement) {
  let rows = 0
  for (let at = gap.previousSibling; at; at = at.previousSibling) rows += newlines(at.textContent) - (at instanceof Element ? gapsIn([at]) : 0)
  return PAD + ROW * rows
}

const LAYOUT: Record<string, (el: HTMLElement) => number> = {
  offsetTop: el => {
    if (el.hasAttribute('data-gap')) return gapTop(el)
    if (el.tagName === 'PRE') return PAD
    return el.dataset.testid === 'step-script-below' ? Math.min(cardPx, shownPx(el.parentElement!.querySelector('pre')!) + 2 * PAD) : 0
  },
  scrollHeight: el => (el.tagName === 'PRE' ? textPx(el) : 0),
  clientHeight: el => (el.tagName === 'PRE' ? shownPx(el) : 0),
}
const own = Object.keys(LAYOUT).map(name => [name, Object.getOwnPropertyDescriptor(HTMLElement.prototype, name)] as const)

beforeEach(() => {
  boxPx = 200
  roomPx = 400
  cardPx = 10_000
  wrapped = 0
  for (const [name, read] of Object.entries(LAYOUT)) Object.defineProperty(HTMLElement.prototype, name, { configurable: true, get(this: HTMLElement) { return read(this) } })
})
afterEach(() => {
  vi.unstubAllGlobals()
  for (const [name, was] of own) {
    if (was) Object.defineProperty(HTMLElement.prototype, name, was)
    else Reflect.deleteProperty(HTMLElement.prototype, name)
  }
})

const steps = (n: number) => `js ${Array.from({ length: n }, (_, i) => `step(${i})`).join('\n')}`
const options = [{ label: 'Allow' }, { label: 'Deny' }]
const questions = (question: string) => [{ question, header: 'Browser js', options, multiSelect: false, choicesOnly: true }]

describe.each([['chat', QuestionCard], ['desktop panel', CompactQuestionCard]] as const)('a script on the %s card', (_where, Card) => {
  const show = (question: string) => render(<Card questions={questions(question)} askId="a1" onSubmit={vi.fn()} />)
  const below = () => screen.getByTestId('step-script-below')

  it('draws a long run of empty lines as one marked row, and keeps the text as it is', () => {
    const script = `js one()${'\n'.repeat(41)}two()\n\n\nthree()${'\n'.repeat(6)}four()${'\n'.repeat(9)}`
    show(script)
    const box = screen.getByRole('region', { name: 'Browser js' })
    expect([...box.querySelectorAll('[data-gap]')].map(gap => gap.getAttribute('data-label'))).toEqual(['40 blank lines', '5 blank lines', '8 blank lines'])
    expect(box.textContent).toBe(script)
    expect(below()).toBeEmptyDOMElement()
  })

  it.each([
    ['five and a last newline', '\n'.repeat(6), ['5 blank lines']],
    ['five and no more', `${'\n'.repeat(5)}`, []],
    ['six and a last newline', '\n'.repeat(7), ['6 blank lines']],
    ['six, the last one of spaces', `${'\n'.repeat(6)}  `, ['5 blank lines']],
    ['five, the last one of spaces', `${'\n'.repeat(5)}  `, []],
    ['six of spaces and no last newline', `\n${Array(6).fill('  ').join('\n')}`, []],
    ['rows of tabs', `\n${'\t\n'.repeat(8)}`, []],
  ])('marks only lines with nothing on them: %s', (_name, end, marks) => {
    show(`js one()${end}`)
    const box = screen.getByRole('region', { name: 'Browser js' })
    expect([...box.querySelectorAll('[data-gap]')].map(gap => gap.getAttribute('data-label'))).toEqual(marks)
    expect(box.textContent).toBe(`js one()${end}`)
  })

  it('counts the lines that follow, those of a marked gap too', () => {
    show(`${steps(12)}${'\n'.repeat(41)}two()`)
    expect(below()).toHaveTextContent('… 43 more lines')
    const box = screen.getByRole('region', { name: 'Browser js' })
    expect(box).toHaveAttribute('tabindex', '0')
    box.scrollTop = 20 * 3
    act(() => { fireEvent.scroll(box) })
    expect(below()).toHaveTextContent('… 1 more line')
    box.scrollTop = 20 * 4
    act(() => { fireEvent.scroll(box) })
    expect(below()).not.toHaveTextContent('more line')
  })

  it('counts a line that is cut in two, however little of it is hidden', () => {
    boxPx = 192
    show(steps(10))
    expect(below()).toHaveTextContent('… 1 more line')
    expect(screen.getByRole('button', { name: 'Show more' })).toBeInTheDocument()
  })

  it('opens the box, which still says what is hidden, and closes it', () => {
    show(steps(42))
    expect(below()).toHaveTextContent('… 32 more lines')
    const box = screen.getByTestId('step-script-text')
    const toggle = screen.getByRole('button', { name: 'Show more' })
    expect(toggle).toHaveAttribute('aria-controls', box.id)
    fireEvent.click(toggle)
    expect(toggle).toHaveAttribute('aria-expanded', 'true')
    expect(below()).toHaveTextContent('… 22 more lines')
    fireEvent.click(screen.getByRole('button', { name: 'Show less' }))
    expect(below()).toHaveTextContent('… 32 more lines')
  })

  it('counts again when the same text wraps anew in a box of the same size', () => {
    const seen = new Map<Element, () => void>()
    vi.stubGlobal('ResizeObserver', class {
      constructor(private readonly said: () => void) {}
      observe(el: Element) { seen.set(el, this.said) }
      unobserve() {}
      disconnect() {}
    })
    show(steps(12))
    expect(below()).toHaveTextContent('… 2 more lines')
    wrapped = 3
    act(() => seen.get(screen.getByTestId('step-script-text').firstElementChild!)?.())
    expect(below()).toHaveTextContent('… 5 more lines')
  })

  it('says it where only the card around a short script cuts it', () => {
    cardPx = PAD + 3 * ROW
    show('js a()\nb()\nc()\nd()\ne()')
    expect(below()).toHaveTextContent('… 2 more lines')
  })

  it('says nothing under a script that is all on screen', () => {
    show('js one()\ntwo()')
    expect(below()).toBeEmptyDOMElement()
    expect(screen.queryByTestId('step-script-toggle')).toBeNull()
  })

  it('names the choices by the call they are for, and the box by its header', () => {
    show('js one()\ntwo()')
    expect(screen.getByRole('group', { name: 'js one() two()' })).toContainElement(screen.getByRole('button', { name: 'Deny' }))
    expect(screen.getByRole('region', { name: 'Browser js' })).toBeInTheDocument()
  })

  it('draws a script past the limit with no box per word', () => {
    const { unmount } = show(steps(4))
    expect(screen.getByTestId('step-script-text').querySelectorAll('[data-token]').length).toBeGreaterThan(0)
    unmount()
    const long = `js ${'a b\n'.repeat(5_100)}${'\n'.repeat(8)}last()`
    show(long)
    const box = screen.getByTestId('step-script-text')
    expect(box.querySelectorAll('[data-token]')).toHaveLength(0)
    expect(box.querySelectorAll('[data-gap]')).toHaveLength(1)
    expect(box.textContent).toBe(long)
  })
})
