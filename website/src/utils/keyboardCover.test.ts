import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { computeAtBottom } from '../hooks/virtualizer/FollowController'
import { scrollToDisplayIndexIn } from '../pages/chat/useScrollManager'
import { contentBelow } from '../pages/chat/browserLiveFit'
import { applySearchHighlights, clearSearchHighlights, getCurrentSearchRange } from './domHighlight'
import { coverBottom, coveredHeight, visibleHeight } from './keyboardCover'
import { scrollRangeToCenter } from './searchScroll'

const KEYBOARD = 300, FULL = 555, ROW = 40, ROWS = 60

/** A list of 40 px rows. With the keyboard up it keeps its height, or is cut short by it. */
function list({ height, covered = 0 }: { height: number; covered?: number }) {
  const el = document.createElement('div')
  el.style.overflowY = 'auto'
  let top = 0
  const content = () => ROWS * ROW + coveredHeight(el)
  Object.defineProperties(el, {
    clientHeight: { value: height },
    scrollHeight: { get: content },
    scrollTop: { get: () => top, set: (v: number) => { top = Math.min(Math.max(0, v), content() - height) } },
  })
  el.scrollTo = ((to: ScrollToOptions) => { el.scrollTop = to.top ?? 0 }) as typeof el.scrollTo
  el.getBoundingClientRect = () => DOMRect.fromRect({ y: 42, height, width: 390 })
  for (let i = 0; i < ROWS; i++) {
    const row = el.appendChild(document.createElement('div'))
    row.dataset.displayIndex = String(i)
    row.textContent = `row ${i}.`
    Object.defineProperty(row, 'offsetHeight', { value: ROW })
    row.getBoundingClientRect = () => DOMRect.fromRect({ y: 42 + i * ROW - top, height: ROW, width: 390 })
  }
  document.body.append(el)
  coverBottom(el, covered)
  return el
}

describe('a list that reaches down behind the keyboard', () => {
  const cancel = vi.fn()
  beforeEach(() => {
    cancel.mockClear()
    Element.prototype.animate = vi.fn(() => ({ cancel })) as unknown as typeof Element.prototype.animate
    vi.spyOn(window, 'scrollBy').mockImplementation(() => {})
  })
  afterEach(() => {
    document.body.replaceChildren()
    delete (Element.prototype as { animate?: unknown }).animate
    vi.restoreAllMocks()
  })
  const short = () => list({ height: FULL - KEYBOARD })
  const behind = () => list({ height: FULL, covered: KEYBOARD })
  const shownAt = (el: HTMLElement, i: number) => i * ROW - el.scrollTop

  it('knows how much of it can be seen', () => {
    expect([visibleHeight(short()), visibleHeight(behind()), visibleHeight(list({ height: FULL }))]).toEqual([255, 255, 555])
  })

  for (const align of ['start', 'center', 'end'] as const) {
    it(`lands a jump to a message (${align}) where it can be seen`, () => {
      const [a, b] = [short(), behind()]
      for (const el of [a, b]) scrollToDisplayIndexIn(el, 30, { align, behavior: 'auto' })
      expect(b.scrollTop).toBe(a.scrollTop)
      expect(shownAt(b, 30)).toBeGreaterThanOrEqual(0)
      expect(shownAt(b, 30) + ROW).toBeLessThanOrEqual(FULL - KEYBOARD)
    })
  }

  it('lands a search match where it can be seen', () => {
    const tops = [short(), behind()].map(el => {
      applySearchHighlights(el, 'row 30.', false, 0)
      const match = getCurrentSearchRange()!
      match.getBoundingClientRect = () => el.children[30].getBoundingClientRect()
      scrollRangeToCenter(match)
      clearSearchHighlights(el)
      return el.scrollTop
    })
    expect(tops[1]).toBe(tops[0])
    expect(tops[1]).toBe(30 * ROW + ROW / 2 - (FULL - KEYBOARD) / 2)
  })

  it('is at the bottom when the last message is above the keyboard', () => {
    const el = behind()
    el.scrollTop = Infinity
    expect(shownAt(el, ROWS - 1) + ROW).toBe(FULL - KEYBOARD)
    expect(computeAtBottom(el, 1)).toBe(true)
    el.scrollTop -= 60
    expect(computeAtBottom(el, 50)).toBe(false)
  })

  it('counts the room behind the keyboard once', () => {
    const el = behind()
    el.style.paddingBottom = '360px' // 60 of its own, and the keyboard's 300
    expect(contentBelow(el, el.children[ROWS - 1].appendChild(document.createElement('div'))) - coveredHeight(el)).toBe(60)
  })

  it('takes its own room back when the keyboard goes, and does nothing twice', () => {
    const el = behind()
    coverBottom(el, KEYBOARD)
    expect(el.animate).toHaveBeenCalledTimes(1)
    coverBottom(el, 0)
    expect(cancel).toHaveBeenCalledTimes(1)
    expect(visibleHeight(el)).toBe(FULL)
  })
})
