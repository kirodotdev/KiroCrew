import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { StepsBox } from './StepsBox'

/** Steps of *height* px each, one under the other, in a window 800px tall. */
function draw(count: number, height: number) {
  vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(800)
  vi.spyOn(HTMLElement.prototype, 'scrollHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return this.querySelector('ol') ? count * height : 0
  })
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    const at = Number(this.getAttribute('data-at') ?? -1)
    return (at < 0 ? { top: 0, bottom: 0 } : { top: at * height, bottom: (at + 1) * height }) as DOMRect
  })
  render(<StepsBox><ol>{Array.from({ length: count }, (_, i) => <li key={i} data-at={i}>step {i}</li>)}</ol></StepsBox>)
  return screen.getByTestId('approval-steps-box').style.maxHeight
}

describe('steps box', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('ends under the last whole step that fits, with room for the cue', () => {
    // Budget 360: steps end at 100, 200, 300; 300 + 42 fits, 400 + 42 does not.
    expect(draw(5, 100)).toBe('342px')
  })

  it('always shows two whole steps', () => {
    expect(draw(4, 300)).toBe('642px')
  })

  it('does not cap steps that fit', () => {
    expect(draw(3, 100)).toBe('')
  })

  it('caps one long step at the budget', () => {
    expect(draw(1, 900)).toBe('360px')
  })
})
