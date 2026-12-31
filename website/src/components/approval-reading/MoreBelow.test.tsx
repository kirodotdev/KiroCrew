import { act, fireEvent, render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { MoreBelow } from './MoreBelow'

/** A reading 1200px tall in a window 800px tall, its cue's pill *pill* px tall once drawn. */
function drawCut(pill: number) {
  vi.spyOn(window, 'innerHeight', 'get').mockReturnValue(800)
  vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (this: Element) {
    return (this.getAttribute('data-reading') !== null ? { top: 0, bottom: 1200 } : { top: 0, bottom: 800 }) as DOMRect
  })
  vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (this: HTMLElement) {
    return this.parentElement?.dataset.testid === 'approval-more-below' ? pill : 0
  })
  render(<div data-reading=""><MoreBelow /></div>)
  // The first look draws the cue; the next one measures the drawn pill.
  act(() => { fireEvent.scroll(document) })
  return screen.getByTestId('approval-more-below').firstElementChild as HTMLElement
}

describe('more below cue', () => {
  afterEach(() => { vi.restoreAllMocks() })

  it('is a round pill on one line', () => {
    const pill = drawCut(26)
    expect(pill.className).toContain('rounded-2xl')
    expect(pill.className).toContain('text-left')
  })

  it('takes the step box corners, left-aligned, once its words wrap', () => {
    const pill = drawCut(50)
    expect(pill.className).toContain('rounded-md')
    expect(pill.className).not.toContain('rounded-2xl')
    expect(pill.className).toContain('text-left')
  })
})
