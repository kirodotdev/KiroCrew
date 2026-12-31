import { afterEach, beforeEach, expect, it, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { CardScroll } from './CardScroll'

// jsdom lays nothing out: the drawing is as tall as its style says, less what its margin takes
// back, and the evidence has *room* px.
let room = 0, width = 420
const art = () => screen.getByTestId('decision-card-drawing')
const isArt = (el: HTMLElement) => el.dataset.testid === 'decision-card-drawing'

beforeEach(() => {
  width = 420
  vi.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockImplementation(() => width)
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
    const tall = parseFloat(art().style.height)
    return isArt(this) ? tall : tall + (parseFloat(art().style.marginBottom) || 0)
  })
  vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(() => room)
})
afterEach(() => vi.restoreAllMocks())

const card = (fit: string, { scales = true, tall = 300 } = {}) => (
  <CardScroll label="q" fit={fit} answers={<p>Yes</p>}>
    <div data-testid="decision-card-drawing" data-scales={scales ? '' : undefined} style={{ height: tall }} />
  </CardScroll>
)
const drawn = () => [art().style.transform, art().style.marginBottom]

it.each([
  ['it fits', 300, 420, ['', '']],
  ['a little is missing: all of it shows', 276, 420, ['scale(0.92)', '-24px']],
  ['a tenth, no more', 270, 420, ['scale(0.9)', '-30px']],
  ['more is missing: it scrolls at its own size', 269, 420, ['', '']],
  ['the narrowest card draws nothing smaller', 295, 309.6, ['', '']],
  ['nor does a wider phone, smaller than there', 276, 335.4, ['', '']],
])('%s', (_name, has, w, want) => {
  room = has
  width = w
  render(card('a'))
  expect(drawn()).toEqual(want)
})

it('a card in a low window scrolls its drawing at its own size', () => {
  room = 276
  const low = (max: number) => <div data-open-face="" style={{ maxHeight: max }}>{card('a')}</div>
  const { unmount } = render(low(396.8))
  expect(drawn()).toEqual(['', ''])
  unmount()
  render(low(398))
  expect(drawn()).toEqual(['scale(0.92)', '-24px'])
})

it('a drawing whose text does not grow with the card keeps its size', () => {
  room = 276
  render(card('a', { scales: false }))
  expect(drawn()).toEqual(['', ''])
})

it('a card of another size is fitted anew, from the drawing\'s own size', () => {
  room = 276
  const { rerender } = render(card('a'))
  room = 285
  rerender(card('b'))
  expect(drawn()).toEqual(['scale(0.95)', '-15px'])
  room = 200
  rerender(card('c'))
  expect(drawn()).toEqual(['', ''])
})
